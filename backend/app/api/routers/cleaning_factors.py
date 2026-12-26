"""数据清洗编排与企业自助因子工坊子路由（从 routes.py 按域拆分，100% 保持原路径兼容）。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel

from backend.app.api.auth_guard import ROLE_DATA_OR_DEMAND, ROLE_DATA_WRITE, require_roles
from backend.app.api.deps import UploadTooLargeError, err, ok, read_upload_bytes_limited, validate_upload_bytes
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import cleaning_orchestrator, factor_studio

router = APIRouter()
_LOG = logging.getLogger(__name__)


class CleaningOpUpdateReq(BaseModel):
    is_enabled: bool | None = None
    params: dict[str, Any] | None = None
    actor: str = "数据管理员"


class CleaningDiagnoseReq(BaseModel):
    playbook_id: str | None = None
    user_intent: str = ""
    auto_execute: bool = False
    actor: str = "数据管理员"


class CleaningApplyReq(BaseModel):
    decision: str = "approve"
    feedback_text: str = ""
    actor: str = "数据管理员"


class FactorDefUpsertReq(BaseModel):
    factor_name: str
    factor_type: str = "自定义"
    source_mode: str = "auto_derived"
    future_availability: str = "known_future"
    applicable_categories: list[str] | None = None
    lag_weeks: int = 0
    corr_threshold: float = 0.28
    vif_threshold: float = 5.0
    formula_spec: dict[str, Any] | None = None
    description: str = ""
    is_enabled: bool = True
    owner: str = "计划员"


class FactorScreenReq(BaseModel):
    recompute_contributions: bool = True
    actor: str = "计划员"


class FactorShadowBacktestReq(BaseModel):
    factor_name: str
    target_nodes: list[str] | None = None
    window_weeks: int | None = None
    min_wape_gain_pct: float | None = None


class FactorPublishReq(BaseModel):
    factor_name: str
    target_nodes: list[str] | None = None
    via_branch: bool = True
    actor: str = "计划员"


@router.get("/cleaning/studio")
def cleaning_studio_api() -> dict[str, Any]:
    with db_session() as conn:
        return ok(cleaning_orchestrator.get_cleaning_studio(conn))


@router.put("/cleaning/operators/{op_id}")
def cleaning_update_operator_api(
    op_id: str,
    body: CleaningOpUpdateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                cleaning_orchestrator.update_cleaning_operator(
                    conn,
                    op_id=op_id,
                    is_enabled=body.is_enabled,
                    params=body.params,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("CLEANING_OP_ERROR", str(exc), 422)


@router.post("/cleaning/diagnose")
def cleaning_diagnose_api(
    body: CleaningDiagnoseReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> dict[str, Any]:
    with db_session() as conn:
        res = cleaning_orchestrator.run_ai_cleaning_diagnosis(
            conn,
            playbook_id=body.playbook_id,
            user_intent=body.user_intent,
            auto_execute=body.auto_execute,
            actor=body.actor,
        )
        try:
            import json as _json
            from backend.app.services import tracing as _tracing

            _tracing.record_span(
                conn,
                span_kind="ai_cleaning",
                name="AI 清洗诊断（12 步按需选步与影子差异）",
                elapsed_ms=40,
                status="ok",
                attributes={
                    "module": "ai_cleaning", "ok": True,
                    "args": {"playbook_id": body.playbook_id, "user_intent": body.user_intent, "auto_execute": body.auto_execute},
                    "input": {"user_intent": body.user_intent, "playbook_id": body.playbook_id},
                    "output": _json.dumps(res, ensure_ascii=False, default=str)[:1500],
                    "result_preview": _json.dumps(res, ensure_ascii=False, default=str)[:8000],
                    "data_recalled": {
                        "selected_steps": [x.get("name") or x.get("op_id") for x in (res.get("selected_steps") or [])][:12],
                        "skipped_steps": [x.get("name") or x.get("op_id") for x in (res.get("skipped_steps") or [])][:12],
                    },
                    "rules": [{"rule_id": "CLEAN-12", "label": "12 步清洗诊断规则", "detail": "仅对体检命中步骤执行并保留影子差异"}],
                },
            )
        except Exception as exc:
            _LOG.warning("cleaning_diagnose record_span failed: %s", exc)
        return ok(res)


@router.post("/cleaning/drafts/{draft_id}/apply")
def cleaning_apply_draft_api(
    draft_id: str,
    body: CleaningApplyReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                cleaning_orchestrator.apply_cleaning_draft(
                    conn,
                    draft_id=draft_id,
                    decision=body.decision,
                    feedback_text=body.feedback_text,
                    actor=body.actor,
                )
            )
    except ValueError as exc:
        return err("CLEANING_APPLY_ERROR", str(exc), 422)


@router.get("/factors/studio")
def factor_studio_api() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(factor_studio.get_factor_studio(conn))


@router.post("/factors/studio/definitions")
def factor_studio_upsert_api(
    body: FactorDefUpsertReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                factor_studio.create_or_update_factor(
                    conn,
                    factor_name=body.factor_name,
                    factor_type=body.factor_type,
                    source_mode=body.source_mode,
                    future_availability=body.future_availability,
                    applicable_categories=body.applicable_categories,
                    lag_weeks=body.lag_weeks,
                    corr_threshold=body.corr_threshold,
                    vif_threshold=body.vif_threshold,
                    formula_spec=body.formula_spec,
                    description=body.description,
                    is_enabled=body.is_enabled,
                    owner=body.owner,
                )
            )
    except ValueError as exc:
        return err("FACTOR_DEF_ERROR", str(exc), 422)


@router.post("/factors/studio/screen")
def factor_studio_screen_api(
    body: FactorScreenReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            factor_studio.auto_derive_and_screen_factors(
                conn,
                recompute_contributions=body.recompute_contributions,
                actor=body.actor,
            )
        )


@router.post("/factors/studio/import")
async def factor_studio_import_api(
    file: UploadFile = File(...),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
    factor_name: str = Query(default=""),
    future_availability: str = Query(default="known_future"),
    categories: str = Query(default="all"),
) -> Any:
    cats = [c.strip() for c in categories.split(",") if c.strip()] or ["all"]
    try:
        content = await read_upload_bytes_limited(file)
        with db_session() as conn:
            return ok(
                factor_studio.import_external_factor_file(
                    conn,
                    filename=file.filename or "factor.csv",
                    content=content,
                    factor_name=factor_name,
                    future_availability=future_availability,
                    applicable_categories=cats,
                )
            )
    except UploadTooLargeError as exc:
        return err("UPLOAD_TOO_LARGE", str(exc), 413)
    except ValueError as exc:
        return err("FACTOR_IMPORT_ERROR", str(exc), 422)


@router.post("/factors/studio/shadow-backtest")
def factor_studio_shadow_backtest_api(
    body: FactorShadowBacktestReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                factor_studio.shadow_backtest_factor(
                    conn,
                    factor_name=body.factor_name,
                    target_nodes=body.target_nodes,
                    window_weeks=body.window_weeks,
                    min_wape_gain_pct=body.min_wape_gain_pct,
                )
            )
    except ValueError as exc:
        return err("FACTOR_BACKTEST_ERROR", str(exc), 422)


@router.post("/factors/studio/publish")
def factor_studio_publish_api(
    body: FactorPublishReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                factor_studio.publish_factor_to_branch(
                    conn,
                    factor_name=body.factor_name,
                    target_nodes=body.target_nodes,
                    actor=body.actor,
                    via_branch=body.via_branch,
                )
            )
    except ValueError as exc:
        return err("FACTOR_PUBLISH_ERROR", str(exc), 422)
