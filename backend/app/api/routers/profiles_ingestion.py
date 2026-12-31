"""SKU 画像、数据接入管道与供应链知识图谱路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    trusted_actor_name,
    ROLE_DATA_OR_DEMAND,
    ROLE_DATA_WRITE,
    ROLE_DEMAND_WRITE,
    require_roles,
)
from backend.app.api.deps import UploadTooLargeError, err, ok, read_upload_bytes_limited
from backend.app.db.connection import db_session
from backend.app.services import graph, ingestion, profiles

router = APIRouter()

class ProfileUpdateReq(BaseModel):
    review_status: str | None = None
    ai_summary: str | None = None
    manual_notes: str | None = None
    risk_explanation: str | None = None
    tags: list[str] | None = None
    actor: str = "计划员"
    reason: str = ""


class IngestionCommitReq(BaseModel):
    job_id: str
    target_table: str | None = None
    column_mapping: dict[str, str] | None = None
    granularity: str | None = None
    unit_multiplier: float = 1.0
    skip_anomalies: bool = True
    save_recipe: bool = True
    recipe_name: str = ""
    actor: str = "计划员"


class ScenarioDraftReq(BaseModel):
    scenario_type: str = "cold_start"
    prompt_hint: str = ""
    weeks: int = Field(default=4, ge=1, le=8)
    version: str | None = None


@router.post("/ingestion/jobs/{job_id}/rollback")
def api_rollback_ingestion_job(
    job_id: str,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> dict[str, Any]:
    from backend.app.services import ingestion as ing_svc

    with db_session() as conn:
        try:
            res = ing_svc.rollback_ingestion_job(conn, job_id=job_id, actor=trusted_actor_name(_user))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(res)


@router.get("/profiles")
def profiles_list(review_status: str | None = Query(default=None)) -> dict[str, Any]:
    with db_session() as conn:
        return ok(profiles.list_profiles(conn, review_status=review_status))


@router.get("/profiles/{sku_id}")
def profile_detail(sku_id: str) -> Any:
    with db_session() as conn:
        data = profiles.get_profile(conn, sku_id)
        if data is None:
            return err("PROFILE_NOT_FOUND", f"未找到 SKU {sku_id} 的画像档案", 404)
        return ok(data)


@router.post("/profiles/generate")
def profiles_generate(
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> dict[str, Any]:
    with db_session() as conn:
        ent = conn.execute("SELECT active_batch_id FROM enterprise_config WHERE id = 1").fetchone()
        bid = str(ent["active_batch_id"]) if ent else "B20261207-03"
        return ok(profiles.generate_profiles_for_batch(conn, bid, generated_by="manual-refresh"))


@router.patch("/profiles/{sku_id}")
def profile_update(
    sku_id: str,
    body: ProfileUpdateReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                profiles.update_profile_review(
                    conn,
                    sku_id=sku_id,
                    review_status=body.review_status,
                    ai_summary=body.ai_summary,
                    manual_notes=body.manual_notes,
                    risk_explanation=body.risk_explanation,
                    tags=body.tags,
                    actor=trusted_actor_name(_user),
                    reason=body.reason,
                )
            )
    except ValueError as exc:
        return err("PROFILE_UPDATE_ERROR", str(exc), 422)


@router.get("/ingestion/state")
def ingestion_state() -> dict[str, Any]:
    with db_session() as conn:
        return ok(ingestion.list_recipes_and_jobs(conn))


@router.post("/ingestion/preview")
async def ingestion_preview(
    file: UploadFile = File(...),
    sheet_name: str | None = Query(default=None),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        content = await read_upload_bytes_limited(file)
        with db_session() as conn:
            return ok(
                ingestion.preview_heterogeneous_file(
                    conn, filename=file.filename or "upload.csv", content=content, sheet_name=sheet_name
                )
            )
    except UploadTooLargeError as exc:
        return err("UPLOAD_TOO_LARGE", str(exc), 413)
    except ValueError as exc:
        return err("INGESTION_PREVIEW_ERROR", str(exc), 422)


@router.post("/ingestion/commit")
def ingestion_commit(
    body: IngestionCommitReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                ingestion.commit_ingestion_job(
                    conn,
                    job_id=body.job_id,
                    target_table=body.target_table,
                    column_mapping=body.column_mapping,
                    granularity=body.granularity,
                    unit_multiplier=body.unit_multiplier,
                    skip_anomalies=body.skip_anomalies,
                    save_recipe=body.save_recipe,
                    recipe_name=body.recipe_name,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("INGESTION_COMMIT_ERROR", str(exc), 422)


@router.get("/graph/metrics")
def graph_flexible_metrics(
    metric: str = Query(...),
    sku_id: str | None = Query(default=None),
    month: str | None = Query(default=None),
    category: str | None = Query(default=None),
    factory: str = Query(default="all"),
    version: str | None = Query(default=None),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                graph.query_flexible_metrics(
                    conn, metric=metric, sku_id=sku_id, month=month, category=category, factory=factory, version=version
                )
            )
    except ValueError as exc:
        return err("GRAPH_METRIC_ERROR", str(exc), 422)


@router.get("/graph/{entity_type}/{entity_id}")
def graph_entity(entity_type: str, entity_id: str, version: str | None = Query(default=None)) -> Any:
    try:
        with db_session() as conn:
            return ok(graph.query_entity_graph(conn, entity_type=entity_type, entity_id=entity_id, version=version))
    except ValueError as exc:
        return err("GRAPH_ENTITY_ERROR", str(exc), 404)


@router.get("/profiles/{sku_id}/analogs")
def profile_analogs(sku_id: str, top_k: int = Query(default=3, ge=1, le=6)) -> Any:
    try:
        with db_session() as conn:
            return ok(profiles.match_analog_skus(conn, sku_id, top_k=top_k))
    except ValueError as exc:
        return err("ANALOG_ERROR", str(exc), 404)


@router.post("/profiles/{sku_id}/ai-enrich")
def profile_ai_enrich(
    sku_id: str,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(profiles.enrich_profile_with_ai(conn, sku_id))
    except ValueError as exc:
        return err("PROFILE_ENRICH_ERROR", str(exc), 422)


@router.post("/profiles/{sku_id}/scenario-draft")
def profile_scenario_draft(
    sku_id: str,
    body: ScenarioDraftReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DEMAND_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                profiles.generate_special_scenario_draft(
                    conn,
                    sku_id=sku_id,
                    scenario_type=body.scenario_type,
                    prompt_hint=body.prompt_hint,
                    weeks=body.weeks,
                    version=body.version,
                )
            )
    except ValueError as exc:
        return err("SCENARIO_DRAFT_ERROR", str(exc), 422)
