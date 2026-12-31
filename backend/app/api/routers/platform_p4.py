"""Wave P4 平台规模化路由：多租户隔离管理、ERP/MES 预置适配配方、动态多维计划层级。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import (
    require_authenticated_in_production,
    require_roles,
    trusted_actor_name,
)
from backend.app.api.deps import ok
from backend.app.config import get_settings
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import erp_recipes, hierarchy_engine, tenant_manager

router = APIRouter(tags=["platform-p4"])


class CreateTenantBody(BaseModel):
    tenant_slug: str = Field(..., min_length=2, max_length=32)
    display_name: str = Field(..., min_length=1, max_length=80)
    industry_pack_id: str = "discrete_mfg"


class CloneTenantBody(BaseModel):
    target_slug: str = Field(..., min_length=2, max_length=32)
    display_name: str = ""


class PreviewErpMapBody(BaseModel):
    entity_type: str = Field(..., min_length=1)
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)


class UpsertHierarchyNodeBody(BaseModel):
    node_id: str = Field(..., min_length=1, max_length=64)
    node_name: str = Field(..., min_length=1, max_length=100)
    parent_id: str = ""
    weight: float = 1.0
    attrs: dict[str, Any] = Field(default_factory=dict)


class RollupBody(BaseModel):
    leaf_values: dict[str, float] = Field(default_factory=dict)


class DisaggregateBody(BaseModel):
    parent_node_id: str = Field(..., min_length=1)
    target_total: float = Field(..., ge=0.0)
    mode: str = "weight"
    locked_values: dict[str, float] = Field(default_factory=dict)
    custom_weights: dict[str, float] = Field(default_factory=dict)
    precision: int = Field(default=2, ge=0, le=6)


# ── 1. Multi-Tenant Control Plane (always hits primary control DB) ───────────


@router.get("/platform/tenants", dependencies=[Depends(require_authenticated_in_production)])
def api_list_tenants() -> Any:
    primary_db = get_settings().db_path
    with db_read_session(primary_db) as conn:
        items = tenant_manager.list_tenants(conn)
    return ok({"items": items, "total": len(items)})


@router.post("/platform/tenants")
def api_create_tenant(
    body: CreateTenantBody,
    user: dict[str, Any] = Depends(require_roles("管理层", "计划经理")),
) -> Any:
    primary_db = get_settings().db_path
    actor = trusted_actor_name(user)
    with db_session(primary_db) as conn:
        try:
            item = tenant_manager.create_tenant(
                conn,
                body.tenant_slug,
                body.display_name,
                body.industry_pack_id,
                actor=actor,
                base_db_path=primary_db,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(item)


@router.post("/platform/tenants/{slug}/clone")
def api_clone_tenant_sandbox(
    slug: str,
    body: CloneTenantBody,
    user: dict[str, Any] = Depends(require_roles("管理层", "计划经理")),
) -> Any:
    primary_db = get_settings().db_path
    actor = trusted_actor_name(user)
    with db_session(primary_db) as conn:
        try:
            item = tenant_manager.clone_tenant_sandbox(
                conn,
                slug,
                body.target_slug,
                display_name=body.display_name,
                actor=actor,
                base_db_path=primary_db,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(item)


@router.delete("/platform/tenants/{slug}")
def api_delete_tenant(
    slug: str,
    confirm_slug: str = Query(default=""),
    user: dict[str, Any] = Depends(require_roles("管理层", "计划经理")),
) -> Any:
    primary_db = get_settings().db_path
    actor = trusted_actor_name(user)
    with db_session(primary_db) as conn:
        try:
            res = tenant_manager.soft_delete_tenant(
                conn,
                slug,
                confirm_slug=confirm_slug,
                actor=actor,
                base_db_path=primary_db,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(res)


@router.post("/platform/tenants/{slug}/restore")
def api_restore_tenant(
    slug: str,
    user: dict[str, Any] = Depends(require_roles("管理层")),
) -> Any:
    primary_db = get_settings().db_path
    actor = trusted_actor_name(user)
    with db_session(primary_db) as conn:
        try:
            res = tenant_manager.restore_tenant(conn, slug, actor=actor, base_db_path=primary_db)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(res)


@router.post("/platform/tenants/{slug}/switch-token")
def api_switch_tenant_token(
    slug: str,
    user: dict[str, Any] = Depends(require_roles("管理层")),
) -> Any:
    """为当前管理员签发绑定目标租户的新会话令牌（A28 安全切换租户）。"""
    from backend.app.db import security

    raw_slug = (slug or "default").strip().lower() or "default"
    primary_db = get_settings().db_path
    with db_read_session(primary_db) as conn:
        if raw_slug != "default" and not tenant_manager.tenant_exists_and_active(conn, raw_slug):
            raise HTTPException(status_code=404, detail=f"租户「{raw_slug}」不存在或已停用")
        _, tv = security.get_user_token_version(conn, str(user["user_id"]))
    new_token = security.issue_session_token(
        str(user["user_id"]),
        str(user["username"]),
        str(user["role"]),
        token_version=tv,
        tenant_id=raw_slug,
    )
    return ok({"tenant_slug": raw_slug, "token": new_token})


# ── 2. Pluggable ERP / MES Adapter Recipes ───────────────────────────────────


@router.get("/platform/erp-recipes", dependencies=[Depends(require_authenticated_in_production)])
def api_list_erp_recipes() -> Any:
    items = erp_recipes.list_erp_recipes()
    return ok({"items": items, "total": len(items)})


@router.get("/platform/erp-recipes/{recipe_id}", dependencies=[Depends(require_authenticated_in_production)])
def api_get_erp_recipe(recipe_id: str) -> Any:
    try:
        item = erp_recipes.get_erp_recipe(recipe_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ok(item)


@router.post("/platform/erp-recipes/{recipe_id}/preview-map")
def api_preview_erp_map(
    recipe_id: str,
    body: PreviewErpMapBody,
    user: dict[str, Any] = Depends(require_roles("管理层", "计划经理", "计划员")),
) -> Any:
    _ = trusted_actor_name(user)
    try:
        res = erp_recipes.preview_erp_record_mapping(recipe_id, body.entity_type, body.sample_rows)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(res)


# ── 3. Dynamic Multi-Dimensional Planning Hierarchy ──────────────────────────


@router.get("/platform/hierarchy/{dim}", dependencies=[Depends(require_authenticated_in_production)])
def api_get_hierarchy(dim: str) -> Any:
    with db_read_session() as conn:
        try:
            nodes = hierarchy_engine.list_hierarchy_nodes(conn, dim)
            tree = hierarchy_engine.build_hierarchy_tree(conn, dim)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok({"dim": dim.lower(), "nodes": nodes, "tree": tree, "total": len(nodes)})


@router.post("/platform/hierarchy/{dim}/nodes")
def api_upsert_hierarchy_node(
    dim: str,
    body: UpsertHierarchyNodeBody,
    user: dict[str, Any] = Depends(require_roles("管理层", "计划经理", "计划员")),
) -> Any:
    actor = trusted_actor_name(user)
    payload = body.model_dump()
    payload["dim"] = dim
    with db_session() as conn:
        try:
            item = hierarchy_engine.upsert_hierarchy_node(conn, payload, actor=actor)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(item)


@router.delete("/platform/hierarchy/{dim}/nodes/{node_id}")
def api_delete_hierarchy_node(
    dim: str,
    node_id: str,
    user: dict[str, Any] = Depends(require_roles("管理层", "计划经理", "计划员")),
) -> Any:
    actor = trusted_actor_name(user)
    with db_session() as conn:
        try:
            res = hierarchy_engine.delete_hierarchy_node(conn, dim, node_id, actor=actor)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(res)


@router.post("/platform/hierarchy/{dim}/rollup")
def api_rollup_hierarchy(
    dim: str,
    body: RollupBody,
    user: dict[str, Any] = Depends(require_roles("管理层", "计划经理", "计划员")),
) -> Any:
    _ = trusted_actor_name(user)
    with db_read_session() as conn:
        try:
            res = hierarchy_engine.rollup_metrics(conn, dim, body.leaf_values)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(res)


@router.post("/platform/hierarchy/{dim}/disaggregate")
def api_disaggregate_hierarchy(
    dim: str,
    body: DisaggregateBody,
    user: dict[str, Any] = Depends(require_roles("管理层", "计划经理", "计划员")),
) -> Any:
    _ = trusted_actor_name(user)
    with db_read_session() as conn:
        try:
            res = hierarchy_engine.disaggregate_top_down(
                conn,
                dim,
                body.parent_node_id,
                body.target_total,
                mode=body.mode,
                locked_values=body.locked_values,
                custom_weights=body.custom_weights,
                precision=body.precision,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(res)
