"""全局配置包、核心策略路由、换线/BOM/类比参数与 LLM 配置路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.app.agent import llm_client
from backend.app.api.auth_guard import (
    trusted_actor_name,
    ROLE_DATA_OR_DEMAND,
    ROLE_DATA_WRITE,
    require_authenticated,
    require_authenticated_in_production,
    require_roles,
)
from backend.app.api.deps import err, ok
from backend.app.api.routers._common import ConfigDecisionReq
from backend.app.db.connection import db_session
from backend.app.services import (
    config_center,
    core_loop,
    forecasting,
    governance,
)

router = APIRouter()


class TemplateApplyReq(BaseModel):
    template_name: str
    actor: str = "管理员"


class ConstraintUpdateReq(BaseModel):
    item_name: str
    value_num: float | None = None
    is_enabled: bool | None = None
    actor: str = "计划员"


class ChangeoverUpdateReq(BaseModel):
    scenario: str
    duration_min: float
    actor: str = "工艺工程师"


class FactorAddReq(BaseModel):
    factor_name: str
    factor_type: str = "外部"
    owner: str = "计划员"


class LlmConfigSaveReq(BaseModel):
    provider_preset: str = "deepseek"
    base_url: str = ""
    api_key: str | None = None
    model: str = ""
    temperature: float = Field(default=0.1, ge=0.0, le=1.5)
    enabled: bool = True
    actor: str = "管理员"


class LlmTestReq(BaseModel):
    provider_preset: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None


@router.get("/config/bundle", deprecated=True, dependencies=[Depends(require_authenticated_in_production)])
def config_bundle() -> dict[str, Any]:
    with db_session() as conn:
        return ok(governance.get_enterprise_config_bundle(conn))


@router.post("/config/template", deprecated=True)
def config_apply_template(
    body: TemplateApplyReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(governance.apply_industry_template(conn, body.template_name, actor=trusted_actor_name(_user)))
    except ValueError as exc:
        return err("TEMPLATE_ERROR", str(exc), 422)


@router.put("/config/constraints", deprecated=True)
def config_update_constraint(
    body: ConstraintUpdateReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                governance.update_constraint(
                    conn,
                    item_name=body.item_name,
                    value_num=body.value_num,
                    is_enabled=body.is_enabled,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("CONSTRAINT_ERROR", str(exc), 422)


@router.put("/config/changeover", deprecated=True)
def config_update_changeover(
    body: ChangeoverUpdateReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员", "排程主管")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                governance.update_changeover(
                    conn, scenario=body.scenario, duration_min=body.duration_min, actor=trusted_actor_name(_user)
                )
            )
    except ValueError as exc:
        return err("CHANGEOVER_ERROR", str(exc), 422)


@router.post("/config/factors", deprecated=True)
def config_add_factor(
    body: FactorAddReq,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(governance.add_factor(conn, factor_name=body.factor_name, factor_type=body.factor_type, owner=body.owner))
    except ValueError as exc:
        return err("FACTOR_ERROR", str(exc), 422)


@router.delete("/config/factors/{factor_name}", deprecated=True)
def config_delete_factor(
    factor_name: str,
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(governance.delete_factor(conn, factor_name))


@router.post("/config/factors/screen", deprecated=True)
def config_screen_factors(
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> dict[str, Any]:
    with db_session() as conn:
        ent = conn.execute("SELECT active_batch_id FROM enterprise_config WHERE id = 1").fetchone()
        bid = str(ent["active_batch_id"]) if ent else "B20261207-03"
        return ok(forecasting.screen_factors(conn, bid, actor="计划员"))


@router.get("/config/llm", dependencies=[Depends(require_authenticated_in_production)])
def config_llm_get() -> dict[str, Any]:
    with db_session() as conn:
        return ok(llm_client.get_public_llm_config(conn))


@router.put("/config/llm")
def config_llm_save(
    body: LlmConfigSaveReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                llm_client.save_llm_config(
                    conn,
                    provider_preset=body.provider_preset,
                    base_url=body.base_url,
                    api_key=body.api_key,
                    model=body.model,
                    temperature=body.temperature,
                    enabled=body.enabled,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        return err("LLM_CONFIG_ERROR", str(exc), 422)


@router.post("/config/llm/test")
def config_llm_test(
    body: LlmTestReq,
    _user: dict[str, Any] = Depends(require_roles("管理层", "数据管理员")),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            llm_client.test_llm_connection(
                conn,
                provider_preset=body.provider_preset,
                base_url=body.base_url,
                api_key=body.api_key,
                model=body.model,
            )
        )


@router.get("/core/config", deprecated=True, dependencies=[Depends(require_authenticated_in_production)])
def core_config_get() -> dict[str, Any]:
    with db_session() as conn:
        return ok(core_loop.get_core_config(conn))


@router.put("/core/config/policy", deprecated=True)
def core_config_policy_update(body: dict[str, Any], _user: Any = Depends(require_roles("管理层", "数据管理员", "需求计划员", "排程主管"))) -> Any:
    try:
        with db_session() as conn:
            patch = body.get("patch") if isinstance(body.get("patch"), dict) else {k: v for k, v in body.items() if k != "actor"}
            return ok(core_loop.update_forecast_and_inventory_policy(conn, patch, actor=str(body.get("actor") or "计划经理")))
    except ValueError as exc:
        return err("CORE_CONFIG_ERROR", str(exc), 422)


@router.put("/core/config/customer-rule", deprecated=True)
def core_config_customer_rule(body: dict[str, Any], _user: Any = Depends(require_roles("管理层", "数据管理员", "需求计划员", "排程主管"))) -> Any:
    try:
        with db_session() as conn:
            return ok(core_loop.upsert_customer_rule(conn, body, actor=str(body.get("actor") or "计划经理")))
    except ValueError as exc:
        return err("CORE_CUSTOMER_RULE_ERROR", str(exc), 422)


@router.put("/core/config/routing/{sku_id}", deprecated=True)
def core_config_routing(sku_id: str, body: dict[str, Any], _user: Any = Depends(require_roles("管理层", "数据管理员", "排程主管"))) -> Any:
    try:
        with db_session() as conn:
            return ok(core_loop.upsert_sku_routing(conn, sku_id, body, actor=str(body.get("actor") or "工艺工程师")))
    except ValueError as exc:
        return err("CORE_ROUTING_ERROR", str(exc), 422)


@router.put("/core/config/changeover", deprecated=True)
def core_config_changeover(body: dict[str, Any], _user: Any = Depends(require_roles("管理层", "数据管理员", "排程主管"))) -> Any:
    try:
        with db_session() as conn:
            return ok(core_loop.upsert_asymmetric_changeover(conn, body, actor=str(body.get("actor") or "工艺工程师")))
    except ValueError as exc:
        return err("CORE_CHANGEOVER_ERROR", str(exc), 422)


@router.put("/core/config/bom/{sku_id}", deprecated=True)
def core_config_bom(sku_id: str, body: dict[str, Any], _user: Any = Depends(require_roles("管理层", "数据管理员", "排程主管"))) -> Any:
    try:
        with db_session() as conn:
            return ok(core_loop.upsert_bom_config(conn, sku_id, body, actor=str(body.get("actor") or "工艺工程师")))
    except ValueError as exc:
        return err("CORE_BOM_ERROR", str(exc), 422)


@router.put("/core/config/analog/{sku_id}", deprecated=True)
def core_config_analog(sku_id: str, body: dict[str, Any], _user: Any = Depends(require_roles("管理层", "数据管理员", "需求计划员", "排程主管"))) -> Any:
    try:
        with db_session() as conn:
            return ok(
                core_loop.upsert_sku_analog(
                    conn, sku_id, str(body.get("analog_sku_id") or ""),
                    scale_factor=float(body.get("scale_factor") or 1.0),
                    actor=str(body.get("actor") or "计划经理"),
                )
            )
    except ValueError as exc:
        return err("CORE_ANALOG_ERROR", str(exc), 422)


@router.get("/core/trace/material/{material_id}")
def core_trace_material(material_id: str) -> dict[str, Any]:
    with db_session() as conn:
        return ok(core_loop.trace_material_impact(conn, material_id))


class FeatureUpdateReq(BaseModel):
    feature_key: str
    enabled: bool | None = None
    mode: str | None = None
    params: dict[str, Any] | None = None
    actor: str = "计划员"


class FeaturePresetReq(BaseModel):
    preset_key: str
    actor: str = "管理员"


@router.get("/features/registry")
def api_get_feature_registry() -> dict[str, Any]:
    from backend.app.services import feature_registry

    with db_session() as conn:
        return ok(feature_registry.get_feature_registry(conn))


@router.post("/features/update")
def api_update_feature(
    body: FeatureUpdateReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    from backend.app.services import feature_registry

    try:
        with db_session() as conn:
            actor = str(user.get("display_name") or user.get("username") or trusted_actor_name(user))
            return ok(
                feature_registry.update_feature(
                    conn,
                    feature_key=body.feature_key,
                    enabled=body.enabled,
                    mode=body.mode,
                    params=body.params,
                    actor=actor,
                )
            )
    except ValueError as exc:
        return err("FEATURE_UPDATE_ERROR", str(exc), 422)


@router.post("/features/apply-preset")
def api_apply_feature_preset(
    body: FeaturePresetReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_WRITE)),
) -> Any:
    from backend.app.services import feature_registry

    try:
        with db_session() as conn:
            actor = str(user.get("display_name") or user.get("username") or trusted_actor_name(user))
            return ok(
                feature_registry.apply_feature_preset(
                    conn,
                    preset_key=body.preset_key,
                    actor=actor,
                )
            )
    except ValueError as exc:
        return err("FEATURE_PRESET_ERROR", str(exc), 422)
