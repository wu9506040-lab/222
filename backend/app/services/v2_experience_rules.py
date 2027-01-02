"""SCM v2 AI 经验规则服务（ai_experience_rules）：默认 SOFT、冲突预检、确认生效与命中统计（GS-06）。"""
from __future__ import annotations

from typing import Any

from backend.app.db.connection import now_iso
from backend.app.services.v2_schema import (
    RULE_STRENGTHS,
    dump_json_text,
    ensure_v2_control_plane_schema,
    parse_json_value,
)

_RULE_COLUMNS = (
    "id, tenant_id, rule_code, title_zh, raw_nl_text, constraint_strength, priority_weight, "
    "scope_json, compiled_dsl_json, conflict_check_status, conflict_detail_json, status, "
    "source_exception_id, hit_count, created_by, approved_by, created_at, updated_at"
)
_DEFAULT_PAGE_LIMIT = 500


class ExperienceRuleError(ValueError):
    pass


def _row_to_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["scope_json"] = parse_json_value(d.get("scope_json"), {})
    d["compiled_dsl_json"] = parse_json_value(d.get("compiled_dsl_json"), {})
    d["conflict_detail_json"] = parse_json_value(d.get("conflict_detail_json"), None)
    return d


def list_experience_rules(
    conn: Any,
    tenant_id: str,
    *,
    status: str | None = None,
    constraint_strength: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    ensure_v2_control_plane_schema(conn)
    page_limit = _DEFAULT_PAGE_LIMIT if limit is None else int(limit)
    if page_limit <= 0 or page_limit > 2000:
        raise ExperienceRuleError("limit 必须在 1..2000 之间")
    sql = f"SELECT {_RULE_COLUMNS} FROM ai_experience_rules WHERE tenant_id = ?"
    params: list[Any] = [str(tenant_id)]
    if status:
        sql += " AND status = ?"
        params.append(status)
    if constraint_strength:
        sql += " AND constraint_strength = ?"
        params.append(constraint_strength)
    sql += (
        " ORDER BY CASE constraint_strength WHEN 'HARD' THEN 0 ELSE 1 END, "
        "priority_weight DESC, rule_code ASC LIMIT ?"
    )
    params.append(page_limit)
    return [_row_to_dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def get_experience_rule(conn: Any, tenant_id: str, rule_code: str) -> dict[str, Any] | None:
    ensure_v2_control_plane_schema(conn)
    row = conn.execute(
        f"SELECT {_RULE_COLUMNS} FROM ai_experience_rules WHERE tenant_id = ? AND rule_code = ? LIMIT 1",
        (str(tenant_id), str(rule_code)),
    ).fetchone()
    return _row_to_dict(row) if row else None


def compile_experience_rule(
    raw_nl_text: str,
    *,
    explicit_hard_escalation: bool = False,
    factory_code: str | None = None,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """口语 -> 结构化默认 SOFT 规则；只有显式升格才生成 HARD（ADR-04）。"""
    text = str(raw_nl_text or "").strip()
    if not text:
        raise ExperienceRuleError("raw_nl_text 不能为空")
    strength = "HARD" if explicit_hard_escalation else "SOFT"
    priority = 90 if explicit_hard_escalation else 50
    scope: dict[str, Any] = {}
    if factory_code:
        scope["factory_code"] = factory_code
    if any(k in text for k in ("不顺延", "不能往后", "必须按期", "永不顺延")):
        title = "客户订单永不顺延" if explicit_hard_escalation else "优先保障客户订单按期（软约束）"
        dsl: dict[str, Any] = {
            "type": "NO_DEFER_BY_CUSTOMER",
            "max_delay_days": 0,
            "allow_violation": strength == "SOFT",
        }
        if customer_code:
            dsl["customer_code"] = customer_code
            scope["customer_codes"] = [customer_code]
    elif any(k in text for k in ("同品类", "同系列", "连续生产", "少换型", "减少换型")):
        title = "同品类优先连产"
        dsl = {
            "type": "PREFER_CONSECUTIVE_SAME_CATEGORY",
            "group_by": "category_code",
            "soft_penalty_weight": 40,
            "allow_violation": True,
        }
        strength = "SOFT"
        priority = 40
    else:
        title = text[:24]
        dsl = {"type": "PREFERENCE_NOTE", "text": text, "allow_violation": True}
        strength = "SOFT"
        priority = 50
    if explicit_hard_escalation:
        dsl["manual_escalation"] = True
    return {
        "title_zh": title,
        "raw_nl_text": text,
        "constraint_strength": strength,
        "priority_weight": priority,
        "scope_json": scope,
        "compiled_dsl_json": dsl,
    }


def _dsl_conflict(a: dict[str, Any], b: dict[str, Any]) -> str | None:
    da = parse_json_value(a.get("compiled_dsl_json"), {})
    db = parse_json_value(b.get("compiled_dsl_json"), {})
    ta, tb = str(da.get("type") or ""), str(db.get("type") or "")
    if ta == "NO_DEFER_BY_CUSTOMER" and tb == "NO_DEFER_BY_CUSTOMER":
        ca, cb = da.get("customer_code"), db.get("customer_code")
        if ca == cb and int(da.get("max_delay_days", 0) or 0) != int(db.get("max_delay_days", 0) or 0):
            return f"同客户 {ca} 的 max_delay_days 冲突"
    if ta == "NO_DEFER_BY_CUSTOMER" and tb == "ALLOW_DEFER_BY_CUSTOMER" and da.get("customer_code") == db.get("customer_code"):
        if int(db.get("max_delay_days", 1) or 0) > 0:
            return f"客户 {da.get('customer_code')} 禁止顺延与允许顺延冲突"
    if tb == "NO_DEFER_BY_CUSTOMER" and ta == "ALLOW_DEFER_BY_CUSTOMER" and da.get("customer_code") == db.get("customer_code"):
        if int(da.get("max_delay_days", 1) or 0) > 0:
            return f"客户 {db.get('customer_code')} 禁止顺延与允许顺延冲突"
    return None


def check_rule_conflict(
    conn: Any,
    tenant_id: str,
    rule: dict[str, Any] | str,
    *,
    persist: bool = True,
) -> dict[str, Any]:
    ensure_v2_control_plane_schema(conn)
    if isinstance(rule, str):
        target = get_experience_rule(conn, tenant_id, rule)
        if not target:
            raise ExperienceRuleError(f"规则不存在: {rule}")
    else:
        target = dict(rule)
    code = str(target.get("rule_code") or "")
    others = [
        r
        for r in list_experience_rules(conn, tenant_id)
        if str(r.get("rule_code")) != code and str(r.get("status")) not in ("ARCHIVED", "DISABLED")
    ]
    conflicts: list[dict[str, Any]] = []
    for other in others:
        reason = _dsl_conflict(target, other)
        if reason:
            conflicts.append({"rule_code": other.get("rule_code"), "reason": reason})
    status = "CONFLICT" if conflicts else "PASSED"
    detail = {
        "checked_rule_codes": [str(o.get("rule_code")) for o in others],
        "conflicts": conflicts,
        "result": status,
        "checked_at": now_iso(),
    }
    if persist and code:
        exists = get_experience_rule(conn, tenant_id, code)
        if exists:
            conn.execute(
                "UPDATE ai_experience_rules SET conflict_check_status = ?, conflict_detail_json = ?, updated_at = ? "
                "WHERE tenant_id = ? AND rule_code = ?",
                (status, dump_json_text(detail), now_iso(), str(tenant_id), code),
            )
    return {"status": status, "detail": detail}


def create_experience_rule(
    conn: Any,
    tenant_id: str,
    rule_code: str,
    *,
    title_zh: str,
    raw_nl_text: str,
    constraint_strength: str = "SOFT",
    priority_weight: int = 50,
    scope_json: dict[str, Any] | None = None,
    compiled_dsl_json: dict[str, Any] | None = None,
    source_exception_id: str | None = None,
    created_by: str = "planner",
    status: str = "DRAFT",
    conflict_check_status: str = "PENDING",
    conflict_detail_json: dict[str, Any] | None = None,
    hit_count: int = 0,
    approved_by: str | None = None,
    run_conflict_check: bool = True,
) -> dict[str, Any]:
    """创建经验规则：默认 SOFT（ADR-04），仅显式传入 HARD 才是人工升格特例。"""
    ensure_v2_control_plane_schema(conn)
    if constraint_strength not in RULE_STRENGTHS:
        raise ExperienceRuleError(f"非法 constraint_strength: {constraint_strength}")
    if not (1 <= int(priority_weight) <= 100):
        raise ExperienceRuleError("priority_weight 必须在 1..100")
    if status not in ("DRAFT", "ACTIVE", "DISABLED", "ARCHIVED"):
        raise ExperienceRuleError(f"非法 status: {status}")
    exists = get_experience_rule(conn, tenant_id, rule_code)
    if exists:
        raise ExperienceRuleError(f"规则已存在: {rule_code}")
    ts = now_iso()
    scope = dict(scope_json or {})
    dsl = dict(compiled_dsl_json or {"type": "PREFERENCE_NOTE", "text": raw_nl_text, "allow_violation": True})
    if constraint_strength == "HARD" and conflict_detail_json is None:
        conflict_detail_json = {"manual_escalation": True, "note": "人工显式升格 HARD 特例；默认规则强度为 SOFT"}
    conn.execute(
        """
        INSERT INTO ai_experience_rules
        (tenant_id, rule_code, title_zh, raw_nl_text, constraint_strength, priority_weight, scope_json,
         compiled_dsl_json, conflict_check_status, conflict_detail_json, status, source_exception_id,
         hit_count, created_by, approved_by, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(tenant_id),
            str(rule_code),
            str(title_zh),
            str(raw_nl_text),
            constraint_strength,
            int(priority_weight),
            dump_json_text(scope),
            dump_json_text(dsl),
            conflict_check_status,
            dump_json_text(conflict_detail_json) if conflict_detail_json is not None else None,
            status,
            source_exception_id,
            int(hit_count),
            created_by,
            approved_by,
            ts,
            ts,
        ),
    )
    if run_conflict_check and conflict_check_status == "PENDING":
        check_rule_conflict(conn, tenant_id, rule_code, persist=True)
    return get_experience_rule(conn, tenant_id, rule_code) or {}


def confirm_activate_rule(
    conn: Any, tenant_id: str, rule_code: str, *, approved_by: str = "planner"
) -> dict[str, Any]:
    """确认生效：必须先 PASSED 冲突预检；PENDING 时自动预检，CONFLICT 拒绝生效。"""
    ensure_v2_control_plane_schema(conn)
    rule = get_experience_rule(conn, tenant_id, rule_code)
    if not rule:
        raise ExperienceRuleError(f"规则不存在: {rule_code}")
    if rule.get("conflict_check_status") == "PENDING":
        check_rule_conflict(conn, tenant_id, rule_code, persist=True)
        rule = get_experience_rule(conn, tenant_id, rule_code) or {}
    if rule.get("conflict_check_status") != "PASSED":
        raise ExperienceRuleError(f"规则 {rule_code} 冲突预检未通过，禁止生效")
    conn.execute(
        "UPDATE ai_experience_rules SET status = 'ACTIVE', approved_by = ?, updated_at = ? "
        "WHERE tenant_id = ? AND rule_code = ?",
        (approved_by, now_iso(), str(tenant_id), str(rule_code)),
    )
    return get_experience_rule(conn, tenant_id, rule_code) or {}


def disable_experience_rule(conn: Any, tenant_id: str, rule_code: str, *, actor: str = "planner") -> dict[str, Any]:
    ensure_v2_control_plane_schema(conn)
    if not get_experience_rule(conn, tenant_id, rule_code):
        raise ExperienceRuleError(f"规则不存在: {rule_code}")
    conn.execute(
        "UPDATE ai_experience_rules SET status = 'DISABLED', updated_at = ? WHERE tenant_id = ? AND rule_code = ?",
        (now_iso(), str(tenant_id), str(rule_code)),
    )
    return get_experience_rule(conn, tenant_id, rule_code) or {}


def get_active_rules_for_context(
    conn: Any,
    tenant_id: str,
    *,
    factory_code: str | None = None,
    customer_code: str | None = None,
    line_code: str | None = None,
    event_type: str | None = None,
) -> list[dict[str, Any]]:
    """按工厂/客户/产线上下文检索生效规则：HARD 优先、优先级权重降序。"""
    rules = list_experience_rules(conn, tenant_id, status="ACTIVE")
    out: list[dict[str, Any]] = []
    for r in rules:
        scope = r.get("scope_json") or {}
        dsl = r.get("compiled_dsl_json") or {}
        if factory_code and scope.get("factory_code") and scope.get("factory_code") != factory_code:
            continue
        scoped_customers = scope.get("customer_codes") or []
        dsl_customer = dsl.get("customer_code")
        if customer_code:
            if scoped_customers and customer_code not in scoped_customers:
                continue
            if dsl_customer and dsl_customer != customer_code:
                continue
        if line_code and scope.get("line_codes") and line_code not in scope.get("line_codes"):
            continue
        if event_type and scope.get("event_types") and event_type not in scope.get("event_types"):
            continue
        out.append(r)
    return out


def increment_rule_hits(conn: Any, tenant_id: str, rule_codes: list[str]) -> dict[str, int]:
    ensure_v2_control_plane_schema(conn)
    updated: dict[str, int] = {}
    for code in dict.fromkeys(str(c) for c in rule_codes if c):
        row = get_experience_rule(conn, tenant_id, code)
        if not row:
            continue
        new_count = int(row.get("hit_count") or 0) + 1
        conn.execute(
            "UPDATE ai_experience_rules SET hit_count = ?, updated_at = ? WHERE tenant_id = ? AND rule_code = ?",
            (new_count, now_iso(), str(tenant_id), code),
        )
        updated[code] = new_count
    return updated


def seed_experience_rule_rows(conn: Any, rows: list[dict[str, Any]]) -> int:
    ensure_v2_control_plane_schema(conn)
    count = 0
    for row in rows:
        if get_experience_rule(conn, row["tenant_id"], row["rule_code"]):
            continue
        conn.execute(
            """
            INSERT INTO ai_experience_rules
            (tenant_id, rule_code, title_zh, raw_nl_text, constraint_strength, priority_weight, scope_json,
             compiled_dsl_json, conflict_check_status, conflict_detail_json, status, source_exception_id,
             hit_count, created_by, approved_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(row["tenant_id"]),
                str(row["rule_code"]),
                str(row["title_zh"]),
                str(row["raw_nl_text"]),
                str(row.get("constraint_strength") or "SOFT"),
                int(row.get("priority_weight") or 50),
                dump_json_text(row.get("scope_json") or {}),
                dump_json_text(row.get("compiled_dsl_json") or {}),
                str(row.get("conflict_check_status") or "PENDING"),
                dump_json_text(row.get("conflict_detail_json"))
                if row.get("conflict_detail_json") is not None
                else None,
                str(row.get("status") or "DRAFT"),
                row.get("source_exception_id"),
                int(row.get("hit_count") or 0),
                str(row.get("created_by") or "seed"),
                row.get("approved_by"),
                str(row.get("created_at") or now_iso()),
                str(row.get("updated_at") or now_iso()),
            ),
        )
        count += 1
    return count
