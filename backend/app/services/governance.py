"""企业配置、统一审核中心与规则知识库治理服务。"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from backend.app.core import llm_client
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import events

def _single_template_view() -> dict[str, dict[str, Any]]:
    from backend.app.services import planning_policy

    return {
        "fmcg_standard": {
            "planning_mode": "MTS 备货为主 + 礼盒 MTO",
            "weights": {"交期权重": 0.5, "换线权重": 0.3, "成本权重": 0.2},
            "freeze_days": 3,
            "description": str(planning_policy.INDUSTRY_TEMPLATES["fmcg_standard"]["description"]),
        }
    }


def get_ops_overview(conn: sqlite3.Connection) -> dict[str, Any]:
    """运维与审核中心总览：待审核异常、批次与 8 步流水线、清洗/因子/模型日志与规则知识库。"""
    cfg = conn.execute("SELECT active_batch_id FROM enterprise_config WHERE id = 1").fetchone()
    active_batch = str(cfg["active_batch_id"]) if cfg else "B20261207-03"

    todos = [dict(r) for r in conn.execute("SELECT * FROM review_todos ORDER BY CASE status WHEN '待审核' THEN 0 ELSE 1 END, todo_id").fetchall()]
    batches = [dict(r) for r in conn.execute("SELECT * FROM pipeline_batches ORDER BY started_at DESC").fetchall()]
    steps = [dict(r) for r in conn.execute("SELECT * FROM pipeline_steps WHERE batch_id = ? ORDER BY step_no", (active_batch,)).fetchall()]
    if not steps and batches:
        steps = [dict(r) for r in conn.execute("SELECT * FROM pipeline_steps WHERE batch_id = ? ORDER BY step_no", (batches[0]["batch_id"],)).fetchall()]
    cleaning_logs = [dict(r) for r in conn.execute("SELECT * FROM cleaning_logs ORDER BY logged_at DESC, id DESC LIMIT 50").fetchall()]
    factor_logs = [dict(r) for r in conn.execute("SELECT * FROM factor_logs ORDER BY logged_at DESC, id DESC LIMIT 50").fetchall()]
    models = [dict(r) for r in conn.execute("SELECT * FROM model_pool ORDER BY COALESCE(backtest_wape, 999)").fetchall()]
    rules = [dict(r) for r in conn.execute("SELECT * FROM knowledge_rules ORDER BY rule_id").fetchall()]
    audits = [dict(r) for r in conn.execute("SELECT * FROM audit_logs ORDER BY logged_at DESC, id DESC LIMIT 60").fetchall()]

    pending_cnt = sum(1 for t in todos if t["status"] == "待审核")
    return {
        "active_batch_id": active_batch,
        "pending_review_count": pending_cnt,
        "todos": todos,
        "batches": batches,
        "pipeline_steps": steps,
        "cleaning_logs": cleaning_logs,
        "factor_logs": factor_logs,
        "models": models,
        "knowledge_rules": rules,
        "audit_logs": audits,
    }


def _next_rule_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT rule_id FROM knowledge_rules").fetchall()
    max_n = max([int(m.group(1)) for r in rows if (m := re.search(r"(\d+)$", str(r["rule_id"])))], default=14)
    return f"KB-{max_n + 1:03d}"


def act_on_review_todo(
    conn: sqlite3.Connection,
    *,
    todo_id: str,
    action: str,
    conclusion: str = "",
    write_kb_rule: bool = True,
    actor: str = "计划主管",
) -> dict[str, Any]:
    """人工处理审核待办：支持 adopt(采纳) / reject(驳回) / fix(修正并回写规则)，联动事件与知识库。"""
    row = conn.execute("SELECT * FROM review_todos WHERE todo_id = ?", (todo_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到审核待办：{todo_id}")

    status_map = {
        "adopt": "已采纳",
        "已采纳": "已采纳",
        "reject": "已驳回",
        "已驳回": "已驳回",
        "fix": "已处理",
        "已处理": "已处理",
    }
    new_status = status_map.get(action.strip().lower()) or status_map.get(action.strip())
    if not new_status:
        raise ValueError(f"不支持的审核动作：{action}")

    ts = now_iso()
    final_conclusion = conclusion.strip() or f"人工{new_status}：{row['title']}"

    conn.execute(
        """
        UPDATE review_todos
        SET status = ?, handler = ?, handled_at = ?, conclusion = ?
        WHERE todo_id = ?
        """,
        (new_status, actor, ts, final_conclusion, todo_id),
    )

    # 若关联的是需求事件（如 E04 / E10 / E34），同步更新对应事件状态
    linked = str(row["linked_obj"] or "")
    updated_events: list[str] = []
    for eid in re.findall(r"\bE\d{2,}\b", linked):
        ev_exists = conn.execute("SELECT 1 FROM demand_events WHERE event_id = ?", (eid,)).fetchone()
        if ev_exists and new_status in ("已采纳", "已驳回"):
            try:
                events.decide_event(conn, event_id=eid, decision=new_status, actor=actor, notes=final_conclusion)
                updated_events.append(eid)
            except ValueError:
                pass

    # 结论回流规则知识库（已配 LLM 时自动提炼泛化规则，未配则回退标准模板）
    kb_rule_id = ""
    if write_kb_rule:
        kb_rule_id = _next_rule_id(conn)
        kb_desc = f"{row['title']}（{new_status}）"
        kb_cond = f"同类异常：{row['linked_obj']}"
        kb_action = final_conclusion
        kb_note = str(row["feedback_rule"] or "审核结论自动回流")

        parsed, ai_mode = llm_client.chat_json(
            conn,
            system_prompt=(
                "你是供应链计划治理专家。请根据人工审核完的一条业务异常待办，提炼一条简明、可复用的规则知识库条目。\n"
                '严格输出纯 JSON：{"description": "简短规则标题(<=24字)", "condition": "触发条件", "action": "标准处置动作"}'
            ),
            user_prompt=(
                f"待办类型：{row['todo_type']}；标题：{row['title']}；关联对象：{row['linked_obj']}；"
                f"AI原建议：{row['ai_advice']}；人工动作：{new_status}；人工结论：{final_conclusion}"
            ),
            temperature=0.1,
        )
        if parsed:
            kb_desc = str(parsed.get("description") or kb_desc)[:48]
            kb_cond = str(parsed.get("condition") or kb_cond)[:80]
            kb_action = str(parsed.get("action") or kb_action)[:120]
            kb_note = f"AI提炼规则({ai_mode}) · 源自 {todo_id}"

        conn.execute(
            """
            INSERT INTO knowledge_rules
            (rule_id, category, description, condition, action, source, created_at, status, hit_count, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                kb_rule_id, str(row["todo_type"]),
                kb_desc, kb_cond, kb_action,
                f"审核 {todo_id}", ts[:10], "生效", 1, kb_note,
            ),
        )

    append_audit(
        conn, actor=actor, action_type="异常审核", target_obj=f"{todo_id} {row['title']}",
        before_val=str(row["status"]), after_val=f"{new_status}" + (f" · 回流 {kb_rule_id}" if kb_rule_id else ""),
        approval_status=new_status, notes=final_conclusion,
    )
    return {
        "todo_id": todo_id,
        "status": new_status,
        "updated_events": updated_events,
        "created_rule_id": kb_rule_id,
    }


def get_enterprise_config_bundle(conn: sqlite3.Connection) -> dict[str, Any]:
    """企业配置中心全量视图：档案、模板、产线、班次停机、换线矩阵、约束权重、因子模型池、数据源与 IO 配置。"""
    ent = conn.execute("SELECT * FROM enterprise_config WHERE id = 1").fetchone()
    return {
        "enterprise": dict(ent) if ent else {},
        "templates": [{"name": k, **v} for k, v in _single_template_view().items()],
        "factories": [dict(r) for r in conn.execute("SELECT * FROM factories ORDER BY factory_code").fetchall()],
        "lines": [dict(r) for r in conn.execute("SELECT * FROM production_lines ORDER BY line_code").fetchall()],
        "shifts_calendar": [dict(r) for r in conn.execute("SELECT * FROM shifts_calendar ORDER BY id").fetchall()],
        "downtime_events": [dict(r) for r in conn.execute("SELECT * FROM downtime_events ORDER BY start_date").fetchall()],
        "changeover_matrix": [dict(r) for r in conn.execute("SELECT * FROM changeover_matrix ORDER BY duration_min").fetchall()],
        "constraints": [dict(r) for r in conn.execute("SELECT * FROM aps_constraints ORDER BY item_type, item_name").fetchall()],
        "factors": [dict(r) for r in conn.execute("SELECT * FROM factor_pool ORDER BY is_whitelisted DESC, factor_name").fetchall()],
        "models": [dict(r) for r in conn.execute("SELECT * FROM model_pool ORDER BY COALESCE(backtest_wape, 999)").fetchall()],
        "data_sources": [dict(r) for r in conn.execute("SELECT * FROM data_sources ORDER BY source_name").fetchall()],
        "io_configs": [dict(r) for r in conn.execute("SELECT * FROM io_configs ORDER BY io_type, config_name").fetchall()],
        "knowledge_rules": [dict(r) for r in conn.execute("SELECT * FROM knowledge_rules ORDER BY rule_id").fetchall()],
        "audit_logs": [dict(r) for r in conn.execute("SELECT * FROM audit_logs ORDER BY logged_at DESC, id DESC LIMIT 40").fetchall()],
    }


def apply_industry_template(conn: sqlite3.Connection, template_name: str, *, actor: str = "管理员") -> dict[str, Any]:
    """兼容旧入口：全站唯一默认预设，统一委托 planning_policy 写入同一权威存储。"""
    from backend.app.services import planning_policy

    code = template_name.strip()
    if code not in planning_policy.INDUSTRY_TEMPLATES:
        if code in ("食品饮料", "fmcg", "default", "食品制造默认规则"):
            code = "fmcg_standard"
        else:
            raise ValueError(f"全站仅保留唯一开箱预设 fmcg_standard（食品制造默认规则），不再支持：{template_name}")
    updated = planning_policy.apply_industry_template(conn, template_code=code, actor=actor)
    return {"industry_tpl": "食品饮料", "planning_mode": "MTS 备货为主 + 礼盒 MTO", "active_template": updated.get("active_template")}


def update_constraint(
    conn: sqlite3.Connection,
    *,
    item_name: str,
    value_num: float | None = None,
    is_enabled: bool | None = None,
    actor: str = "计划员",
) -> dict[str, Any]:
    """兼容旧入口：映射到单一权威计划规则（不再直接改投影表，避免参数冲突）。"""
    from backend.app.services import planning_policy

    mapping = {
        "冻结期": "freeze_days",
        "每日工时": "default_shift_hours",
        "换线时间": "standard_changeover_minutes",
        "交期权重": "line_weight_delivery",
        "换线权重": "line_weight_changeover",
        "成本权重": "line_weight_cost",
        "加班工时上限": "overtime_hours_cap",
        "允许周末加班": "allow_weekend_overtime",
        "周末加班工时上限": "weekend_overtime_cap_hours",
        "加班综合费率": "overtime_cost_per_hour",
        "外协单件成本": "subcontract_cost_per_case",
        "延交沟通折扣成本": "delay_cost_per_case",
        "夜班日增工时": "extra_shift_hours_per_day",
        "夜班周增成本": "extra_shift_weekly_cost",
    }
    field = mapping.get(item_name)
    if field is None:
        raise ValueError(f"「{item_name}」不属于统一计划规则，请到配置与排障中心对应业务模块维护")
    val: Any = bool(is_enabled) if (is_enabled is not None and field == "allow_weekend_overtime") else value_num
    if val is None:
        raise ValueError("请提供要修改的数值")
    cur = planning_policy.get_shared_policy(conn)["policy"]
    before = cur.get(field)
    res = planning_policy.update_shared_policy(conn, patch={field: val}, actor=actor)
    return {"item_name": item_name, "value_num": float(value_num) if value_num is not None else before, "is_enabled": True if is_enabled is None else bool(is_enabled), "field": field, "policy": res["policy"]}


def update_changeover(
    conn: sqlite3.Connection,
    *,
    scenario: str,
    duration_min: float,
    actor: str = "工艺工程师",
) -> dict[str, Any]:
    from backend.app.services import config_center

    res = config_center.save_changeover_matrix(conn, {"scenario": scenario, "duration_min": duration_min}, actor=actor)
    return {"scenario": res["scenario"], "duration_min": res["duration_min"]}


def add_factor(
    conn: sqlite3.Connection,
    *,
    factor_name: str,
    factor_type: str = "外部",
    owner: str = "计划员",
) -> dict[str, Any]:
    name = factor_name.strip()
    if not name:
        raise ValueError("因子名称不能为空")
    conn.execute(
        """
        INSERT INTO factor_pool
        (factor_name, factor_type, is_whitelisted, correlation, vif, verdict, verdict_reason, verdict_date, owner, affected_models, notes)
        VALUES (?, ?, 0, NULL, NULL, '待观察', '新入池待下批次相关性与 VIF 校验', ?, ?, '不参与训练', '人工新增')
        ON CONFLICT(factor_name) DO UPDATE SET
            factor_type=excluded.factor_type, is_whitelisted=excluded.is_whitelisted,
            verdict=excluded.verdict, verdict_reason=excluded.verdict_reason,
            verdict_date=excluded.verdict_date, owner=excluded.owner, notes=excluded.notes
        """,
        (name, factor_type, now_iso()[:10], owner),
    )
    append_audit(
        conn, actor=owner, action_type="新增因子", target_obj=name,
        before_val="—", after_val=f"{name} ({factor_type} / 待观察)", approval_status="已生效",
        notes="将在下次重算时自动做相关性与共线性校验",
    )
    return {"factor_name": name, "factor_type": factor_type, "verdict": "待观察"}


def delete_factor(conn: sqlite3.Connection, factor_name: str, *, actor: str = "计划员") -> dict[str, Any]:
    conn.execute("DELETE FROM factor_pool WHERE factor_name = ?", (factor_name,))
    append_audit(
        conn, actor=actor, action_type="移除因子", target_obj=factor_name,
        before_val="因子池内", after_val="已移除", approval_status="已生效",
        notes="不影响历史批次",
    )
    return {"deleted": factor_name}


def toggle_knowledge_rule(
    conn: sqlite3.Connection,
    *,
    rule_id: str,
    status: str,
    actor: str = "计划主管",
) -> dict[str, Any]:
    if status not in ("生效", "已调整", "停用"):
        raise ValueError(f"非法规则状态：{status}")
    row = conn.execute("SELECT status, description FROM knowledge_rules WHERE rule_id = ?", (rule_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到知识规则：{rule_id}")
    if rule_id in ("KB-008", "KB-010") and status == "停用":
        raise ValueError(f"{rule_id}（{row['description']}）属于系统强制底线规则，不可停用")
    conn.execute("UPDATE knowledge_rules SET status = ? WHERE rule_id = ?", (status, rule_id))
    append_audit(
        conn, actor=actor, action_type="知识规则变更", target_obj=rule_id,
        before_val=str(row["status"]), after_val=status, approval_status="已生效",
        notes=str(row["description"]),
    )
    return {"rule_id": rule_id, "status": status}
