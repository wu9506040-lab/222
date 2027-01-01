"""SCM v2 神经符号 AI 入口服务（P3-1）：
- 一句话异常解析：仅抽取结构化异常字段，不计算排程/库存/KPI 数字；
- 一句话经验规则编译：仅生成默认 SOFT 软约束草案并自动冲突预检，绝不自动保存或直接生效；
- 复用仓库现有 `llm_client.chat_json`，无 API Key 或上游不可用时优雅降级（不抛 500）。
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from backend.app.core import llm_client
from backend.app.services import v2_experience_rules as rule_svc
from backend.app.services.v2_time import today_utc8_iso

logger = logging.getLogger(__name__)

ALLOWED_EVENT_TYPES = ("RUSH_ORDER", "LINE_OUTAGE", "RM_QC_REJECT")
_DATE_TEXT_RE = r"^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$"

DEGRADED_MESSAGE_PARSE = (
    "尚未配置可用的大模型 API Key（DeepSeek / OpenAI 兼容接口），无法进行一句话异常解析。"
    "请先在模型配置中填写 API Key 后重试，或直接使用手工异常入口，由确定性引擎计算三方案。"
)
DEGRADED_MESSAGE_RULE = (
    "尚未配置可用的大模型 API Key（DeepSeek / OpenAI 兼容接口），无法进行一句话经验规则编译。"
    "请先在模型配置中填写 API Key 后重试，当前不会自动生成或生效任何规则。"
)
CONSTRAINT_NOTE = "大模型仅负责口语字段抽取/整理，不计算排程、库存与 KPI 数字；所有数字由确定性引擎计算。"


class AICopilotError(ValueError):
    """AI 入口业务/协议错误（由路由转为 422，不让 500 泄漏）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ParsedExceptionDraft(BaseModel):
    """严格异常事件 Schema：禁止额外字段（例如 LLM 自造的 KPI/排程数字会被直接拒绝）。"""

    model_config = ConfigDict(extra="forbid")

    event_type: Literal["RUSH_ORDER", "LINE_OUTAGE", "RM_QC_REJECT"]
    line_code: str | None = None
    item_code: str | None = None
    batch_no: str | None = None
    order_no: str | None = None
    affected_qty: float | None = Field(default=None, ge=0)
    due_date: str | None = None
    customer_code: str | None = None
    customer_tier: str | None = None
    priority_level: int | None = Field(default=None, ge=1, le=9)
    outage_start_time: str | None = None
    outage_end_time: str | None = None
    raw_description: str = ""

    @field_validator("due_date", "outage_start_time", "outage_end_time")
    @classmethod
    def _check_date_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned:
            return None
        import re

        if not re.match(_DATE_TEXT_RE, cleaned):
            raise ValueError("日期时间格式必须为 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS")
        return cleaned

    @field_validator("line_code", "item_code", "batch_no", "order_no", "customer_code", "customer_tier")
    @classmethod
    def _strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None


class RuleExtraction(BaseModel):
    """经验规则抽取 Schema：LLM 只输出可核对的文本/权重/范围，DSL 由确定性编译器生成。"""

    model_config = ConfigDict(extra="forbid")

    title_zh: str = Field(min_length=1, max_length=80)
    normalized_text: str = Field(min_length=1, max_length=500)
    priority_weight: int | None = Field(default=None, ge=1, le=100)
    constraint_strength: str | None = None
    factory_code: str | None = None
    customer_code: str | None = None


def _llm_configured(conn: Any) -> bool:
    try:
        return bool(llm_client.get_effective_llm_config(conn).configured)
    except Exception as exc:  # noqa: BLE001
        logger.debug("读取 LLM 配置失败，按未配置降级处理: %s", exc)
        return False


def _call_llm_json(conn: Any, *, system_prompt: str, user_prompt: str) -> tuple[dict[str, Any] | None, str, str]:
    """返回 (parsed_json, source_or_reason, detail)；未配置/不可用时 parsed_json=None 且绝不抛异常。"""
    try:
        data, source = llm_client.chat_json(
            conn,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=0.0,
            timeout=20.0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM 调用异常，降级处理: %s", exc)
        return None, "llm_unavailable", f"{type(exc).__name__}"
    if data is None:
        reason = "llm_unavailable" if _llm_configured(conn) else "llm_unconfigured"
        return None, reason, str(source or "local_fallback")
    return data, str(source or "llm"), ""


def _normalize_reference_date(reference_date: str | None) -> str:
    raw = str(reference_date or "").strip()
    if not raw:
        return today_utc8_iso()
    try:
        return date.fromisoformat(raw[:10]).isoformat()
    except ValueError as exc:
        raise AICopilotError("AI_PARSE_INPUT_ERROR", "reference_date 必须为 YYYY-MM-DD") from exc


def _missing_exception_fields(draft: ParsedExceptionDraft) -> list[str]:
    missing: list[str] = []
    if draft.event_type == "RUSH_ORDER":
        if not draft.item_code:
            missing.append("item_code")
        if draft.affected_qty is None or draft.affected_qty <= 0:
            missing.append("affected_qty")
        if not draft.due_date:
            missing.append("due_date")
    elif draft.event_type == "LINE_OUTAGE":
        if not draft.line_code:
            missing.append("line_code")
        if not draft.outage_start_time:
            missing.append("outage_start_time")
    else:
        if not draft.item_code:
            missing.append("item_code")
        if not draft.batch_no:
            missing.append("batch_no")
    return missing


def _degraded_payload(
    *,
    reason: str,
    message: str,
    reference_date: str | None,
    actor: str,
    rule_mode: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "degraded": True,
        "reason": reason,
        "message": message,
        "persisted": False,
        "requires_confirmation": True,
        "requested_by": actor,
    }
    if rule_mode:
        payload.update({"draft": None, "conflict_check": None, "guardrail_notes": []})
    else:
        payload.update({"draft": None, "missing_fields": [], "ready": False, "reference_date": reference_date})
    return payload


def parse_exception_with_ai(
    conn: Any,
    *,
    tenant_id: str,
    factory_code: str,
    text: str,
    reference_date: str | None = None,
    actor: str = "system",
) -> dict[str, Any]:
    """自然语言 -> 严格 Schema 异常事件草案；不调用排程/数值引擎，不写库。"""
    if not str(tenant_id or "").strip() or not str(factory_code or "").strip():
        raise AICopilotError("AI_PARSE_INPUT_ERROR", "tenant_id 与 factory_code 必填")
    raw_text = str(text or "").strip()
    if not raw_text:
        raise AICopilotError("AI_PARSE_INPUT_ERROR", "异常描述不能为空")
    ref_date = _normalize_reference_date(reference_date)
    system_prompt = (
        "你是 SCM v2 的异常事件字段抽取器。只把用户口语解析为严格 JSON 对象，"
        "严禁输出任何排程、产能、库存、缺口、OTIF、KPI 或利润数字，也不要输出解释文字、Markdown 或额外键。\n"
        "只允许以下键：event_type, line_code, item_code, batch_no, order_no, affected_qty, due_date, "
        "customer_code, customer_tier, priority_level, outage_start_time, outage_end_time, raw_description。\n"
        "event_type 仅允许 RUSH_ORDER / LINE_OUTAGE / RM_QC_REJECT。\n"
        "日期使用 YYYY-MM-DD；用户说“明天/后天”时仅按给定参考日期推算日期。未提及的字段填 null。\n"
        "RUSH_ORDER 需要 item_code、affected_qty、due_date（可选 order_no/customer_code/customer_tier/priority_level）；\n"
        "LINE_OUTAGE 需要 line_code、outage_start_time、outage_end_time；\n"
        "RM_QC_REJECT 需要 item_code、batch_no、affected_qty。\n"
        "raw_description 保留原始描述文本。"
    )
    user_prompt = f"参考日期：{ref_date}\n原始描述：{raw_text}"
    data, source, _detail = _call_llm_json(conn, system_prompt=system_prompt, user_prompt=user_prompt)
    if data is None:
        return _degraded_payload(
            reason=source,
            message=DEGRADED_MESSAGE_PARSE,
            reference_date=ref_date,
            actor=actor,
        )
    try:
        draft = ParsedExceptionDraft.model_validate(data)
    except ValidationError as exc:
        raise AICopilotError(
            "AI_PARSE_SCHEMA_INVALID",
            f"模型输出未通过严格异常事件 Schema 校验（禁止额外 KPI/排程字段）: {exc.errors()[:2]}",
        ) from exc
    if not draft.raw_description:
        draft = draft.model_copy(update={"raw_description": raw_text})
    missing = _missing_exception_fields(draft)
    return {
        "degraded": False,
        "reason": "",
        "model": source,
        "reference_date": ref_date,
        "draft": draft.model_dump(),
        "missing_fields": missing,
        "ready": len(missing) == 0,
        "persisted": False,
        "requires_confirmation": True,
        "requested_by": actor,
        "constraint_note": CONSTRAINT_NOTE,
    }


def compile_rule_with_ai(
    conn: Any,
    *,
    tenant_id: str,
    raw_nl_text: str,
    factory_code: str | None = None,
    customer_code: str | None = None,
    actor: str = "system",
) -> dict[str, Any]:
    """自然语言 -> 默认 SOFT 经验规则草案 + 自动冲突预检；不落库、不自动生效。"""
    if not str(tenant_id or "").strip():
        raise AICopilotError("AI_RULE_INPUT_ERROR", "tenant_id 必填")
    raw_text = str(raw_nl_text or "").strip()
    if not raw_text:
        raise AICopilotError("AI_RULE_INPUT_ERROR", "经验描述不能为空")
    system_prompt = (
        "你是 SCM v2 的经验规则整理助手。把用户的口语业务经验整理为严格 JSON，只输出以下键，"
        "不要输出 Markdown、解释或额外键：\n"
        "{\n"
        '  "title_zh": "不超过 24 字的简明中文标题",\n'
        '  "normalized_text": "保留原意的规范化业务规则文本",\n'
        '  "priority_weight": 1 到 100 的整数,\n'
        '  "constraint_strength": "SOFT",\n'
        '  "factory_code": "仅当用户明确提到工厂/产线范围时填写，否则 null",\n'
        '  "customer_code": "仅当用户明确提到具体客户编码时填写，否则 null"\n'
        "}\n"
        "业务经验默认是 SOFT 软约束，禁止输出 HARD 或任何人工升格标记。"
    )
    user_prompt = f"口语业务经验：{raw_text}"
    data, source, _detail = _call_llm_json(conn, system_prompt=system_prompt, user_prompt=user_prompt)
    if data is None:
        return _degraded_payload(
            reason=source,
            message=DEGRADED_MESSAGE_RULE,
            reference_date=None,
            actor=actor,
            rule_mode=True,
        )
    try:
        extracted = RuleExtraction.model_validate(data)
    except ValidationError as exc:
        raise AICopilotError(
            "AI_RULE_SCHEMA_INVALID",
            f"模型输出未通过经验规则 Schema 校验: {exc.errors()[:2]}",
        ) from exc

    guardrail_notes: list[str] = []
    proposed_strength = str(extracted.constraint_strength or "SOFT").strip().upper()
    if proposed_strength != "SOFT":
        guardrail_notes.append(f"模型尝试输出 {proposed_strength}，已按 ADR-04 强制保持默认 SOFT 软约束")
    scope_factory = str(factory_code or extracted.factory_code or "").strip() or None
    scope_customer = str(customer_code or extracted.customer_code or "").strip() or None
    compiled = rule_svc.compile_experience_rule(
        extracted.normalized_text,
        explicit_hard_escalation=False,
        factory_code=scope_factory,
        customer_code=scope_customer,
    )
    compiled_dsl = dict(compiled.get("compiled_dsl_json") or {})
    compiled_dsl.pop("manual_escalation", None)
    compiled_dsl["allow_violation"] = True
    priority = int(extracted.priority_weight if extracted.priority_weight is not None else compiled.get("priority_weight") or 50)
    priority = max(1, min(100, priority))
    draft: dict[str, Any] = {
        "rule_code": "",
        "title_zh": (extracted.title_zh or compiled.get("title_zh") or raw_text[:24]).strip(),
        "raw_nl_text": raw_text,
        "constraint_strength": "SOFT",
        "priority_weight": priority,
        "scope_json": dict(compiled.get("scope_json") or {}),
        "compiled_dsl_json": compiled_dsl,
        "status": "DRAFT",
        "source_exception_id": None,
        "conflict_check_status": "PENDING",
        "conflict_detail_json": None,
    }
    conflict = rule_svc.check_rule_conflict(conn, tenant_id, draft, persist=False)
    draft["conflict_check_status"] = conflict.get("status") or "PENDING"
    draft["conflict_detail_json"] = conflict.get("detail")
    return {
        "degraded": False,
        "reason": "",
        "model": source,
        "draft": draft,
        "conflict_check": conflict,
        "guardrail_notes": guardrail_notes,
        "persisted": False,
        "requires_confirmation": True,
        "status": "DRAFT",
        "requested_by": actor,
        "message": "已生成默认 SOFT 经验规则草案并完成冲突预检；尚未保存或生效，请人工确认后保存草稿，再在规则列表一键确认生效。",
    }
