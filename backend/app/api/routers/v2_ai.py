"""SCM v2 神经符号 AI 入口 API（P3-1）：/api/v1/v2/ai/*。

- POST /v2/ai/parse-exception：自然语言异常解析为严格 Schema 事件草案（不计算排程/KPI，不写库）；
- POST /v2/ai/compile-rule：自然语言经验编译为默认 SOFT 软约束草案并自动冲突预检（不写库、不自动生效）。
写操作全部强 RBAC，审计操作人只取服务端验签令牌的 trusted_actor_name。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    ROLE_APS_WRITE,
    ROLE_DATA_OR_DEMAND,
    assert_tenant_access,
    require_roles,
    trusted_actor_name,
)
from backend.app.api.deps import err, ok
from backend.app.db.connection import db_session
from backend.app.services import v2_ai_copilot as copilot

router = APIRouter(prefix="/v2/ai", tags=["v2-ai-copilot"])


class ParseExceptionReq(BaseModel):
    tenant_id: str = Field(min_length=1)
    factory_code: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=1000)
    reference_date: str | None = None


class CompileRuleReq(BaseModel):
    tenant_id: str = Field(min_length=1)
    raw_nl_text: str = Field(min_length=1, max_length=1000)
    factory_code: str | None = None
    customer_code: str | None = None


@router.post("/parse-exception")
def parse_exception(
    body: ParseExceptionReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_APS_WRITE)),
) -> Any:
    try:
        assert_tenant_access(_user, body.tenant_id)
        actor = trusted_actor_name(_user)
        with db_session() as conn:
            data = copilot.parse_exception_with_ai(
                conn,
                tenant_id=body.tenant_id,
                factory_code=body.factory_code,
                text=body.text,
                reference_date=body.reference_date,
                actor=actor,
            )
            return ok(data)
    except copilot.AICopilotError as exc:
        return err(exc.code, str(exc), 422)


@router.post("/compile-rule")
def compile_rule(
    body: CompileRuleReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        assert_tenant_access(_user, body.tenant_id)
        actor = trusted_actor_name(_user)
        with db_session() as conn:
            data = copilot.compile_rule_with_ai(
                conn,
                tenant_id=body.tenant_id,
                raw_nl_text=body.raw_nl_text,
                factory_code=body.factory_code,
                customer_code=body.customer_code,
                actor=actor,
            )
            return ok(data)
    except copilot.AICopilotError as exc:
        return err(exc.code, str(exc), 422)
