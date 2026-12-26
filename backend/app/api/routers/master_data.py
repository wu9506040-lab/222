"""WP-D5 主数据 CRUD 与标准化企业数据包导入子路由（全写路由强制 RBAC 守卫，读路由强制只读会话）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import require_authenticated_in_production, require_roles
from backend.app.api.deps import err, ok
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import ingestion, master_data, onboarding_wizard

router = APIRouter()

_MASTER_WRITE_ROLES = ("管理层", "数据管理员")


class FactoryReq(BaseModel):
    factory_code: str
    factory_name: str
    location: str = ""
    lines_text: str = ""
    planner: str = ""
    timezone: str = "Asia/Shanghai"
    status: str = "启用"


class WarehouseReq(BaseModel):
    warehouse_code: str
    warehouse_name: str
    role: str = "RDC"
    region: str = ""
    capacity_cases: float = 10000.0
    freight_per_truck: float = 10000.0
    cases_per_truck: float = 1500.0
    is_active: bool = True


class ChannelReq(BaseModel):
    channel_name: str
    description: str = ""
    order_trait: str = ""
    data_source: str = ""
    owner: str = ""


class ProductionLineReq(BaseModel):
    line_code: str
    line_name: str
    factory_code: str
    category: str = "通用"
    shift_text: str = "08:00-20:00"
    workdays_per_wk: int = 6
    hours_per_day: float = 12.0
    std_rate: float = 100.0
    eff_ratio: float = 0.92
    net_rate: float | None = None
    changeover_min: float = 30.0
    status: str = "启用"
    notes: str = ""


class SkuReq(BaseModel):
    sku_id: str
    sku_name: str
    brand: str = ""
    category: str = "通用"
    main_channel: str = ""
    main_line: str = ""
    factory_code: str
    unit: str = "件"
    shelf_life_days: int | None = None
    demand_class: str = "B-Y"
    status: str = "在售"
    unit_price: float = 0.0
    unit_cost: float = 0.0
    gross_margin: float = 0.0
    owner: str = ""


class MaterialReq(BaseModel):
    material_id: str
    material_name: str
    unit: str = "kg"
    supplier: str = ""
    lead_time_days: int = 7
    safety_stock: float = 0.0
    moq: float = 0.0
    notes: str = ""


class BomItemReq(BaseModel):
    sku_id: str
    material_id: str
    usage_per_unit: float | None = None
    qty_per_unit: float | None = None
    unit: str = ""
    scrap_rate: float = 0.0
    notes: str = ""


class UnitConversionReq(BaseModel):
    sku_id: str = "*"
    unit_name: str
    factor_to_base: float = Field(gt=0)
    is_base: bool = False
    notes: str = ""


class AnalyzeMaterialsReq(BaseModel):
    policy_text: str = ""
    sample_headers: list[str] = Field(default_factory=list)
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)


class CanonicalImportReq(BaseModel):
    payload: dict[str, Any]


# ── Factories ────────────────────────────────────────────────────────────────

@router.get("/master-data/factories", dependencies=[Depends(require_authenticated_in_production)])
def md_list_factories() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": master_data.list_factories(conn)})


@router.post("/master-data/factories")
def md_create_factory(body: FactoryReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.upsert_factory(conn, body.model_dump(), actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


@router.put("/master-data/factories/{factory_code}")
def md_update_factory(factory_code: str, body: FactoryReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            data = {**body.model_dump(), "factory_code": factory_code}
            return ok(master_data.upsert_factory(conn, data, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


@router.delete("/master-data/factories/{factory_code}")
def md_delete_factory(factory_code: str, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.delete_factory(conn, factory_code, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


# ── Warehouses ───────────────────────────────────────────────────────────────

@router.get("/master-data/warehouses", dependencies=[Depends(require_authenticated_in_production)])
def md_list_warehouses() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": master_data.list_warehouses(conn)})


@router.post("/master-data/warehouses")
def md_create_warehouse(body: WarehouseReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.upsert_warehouse(conn, body.model_dump(), actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


@router.put("/master-data/warehouses/{warehouse_code}")
def md_update_warehouse(warehouse_code: str, body: WarehouseReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            data = {**body.model_dump(), "warehouse_code": warehouse_code}
            return ok(master_data.upsert_warehouse(conn, data, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


@router.delete("/master-data/warehouses/{warehouse_code}")
def md_delete_warehouse(warehouse_code: str, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.delete_warehouse(conn, warehouse_code, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


# ── Channels ─────────────────────────────────────────────────────────────────

@router.get("/master-data/channels", dependencies=[Depends(require_authenticated_in_production)])
def md_list_channels() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": master_data.list_channels(conn)})


@router.post("/master-data/channels")
def md_create_channel(body: ChannelReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.upsert_channel(conn, body.model_dump(), actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


@router.put("/master-data/channels/{channel_name}")
def md_update_channel(channel_name: str, body: ChannelReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            data = {**body.model_dump(), "channel_name": channel_name}
            return ok(master_data.upsert_channel(conn, data, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


@router.delete("/master-data/channels/{channel_name}")
def md_delete_channel(channel_name: str, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.delete_channel(conn, channel_name, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


# ── Production Lines ─────────────────────────────────────────────────────────

@router.get("/master-data/production-lines", dependencies=[Depends(require_authenticated_in_production)])
def md_list_lines() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": master_data.list_production_lines(conn)})


@router.post("/master-data/production-lines")
def md_create_line(body: ProductionLineReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.upsert_production_line(conn, body.model_dump(), actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("INVALID_REFERENCE", str(exc), 422)


@router.put("/master-data/production-lines/{line_code}")
def md_update_line(line_code: str, body: ProductionLineReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            data = {**body.model_dump(), "line_code": line_code}
            return ok(master_data.upsert_production_line(conn, data, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("INVALID_REFERENCE", str(exc), 422)


@router.delete("/master-data/production-lines/{line_code}")
def md_delete_line(line_code: str, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.delete_production_line(conn, line_code, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


# ── SKUs ─────────────────────────────────────────────────────────────────────

@router.get("/master-data/skus", dependencies=[Depends(require_authenticated_in_production)])
def md_list_skus() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": master_data.list_skus(conn)})


@router.post("/master-data/skus")
def md_create_sku(body: SkuReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.upsert_sku(conn, body.model_dump(), actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("INVALID_REFERENCE", str(exc), 422)


@router.put("/master-data/skus/{sku_id}")
def md_update_sku(sku_id: str, body: SkuReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            data = {**body.model_dump(), "sku_id": sku_id}
            return ok(master_data.upsert_sku(conn, data, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("INVALID_REFERENCE", str(exc), 422)


@router.delete("/master-data/skus/{sku_id}")
def md_delete_sku(sku_id: str, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.delete_sku(conn, sku_id, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


# ── Materials ────────────────────────────────────────────────────────────────

@router.get("/master-data/materials", dependencies=[Depends(require_authenticated_in_production)])
def md_list_materials() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": master_data.list_materials(conn)})


@router.post("/master-data/materials")
def md_create_material(body: MaterialReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.upsert_material(conn, body.model_dump(), actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


@router.put("/master-data/materials/{material_id}")
def md_update_material(material_id: str, body: MaterialReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            data = {**body.model_dump(), "material_id": material_id}
            return ok(master_data.upsert_material(conn, data, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


@router.delete("/master-data/materials/{material_id}")
def md_delete_material(material_id: str, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.delete_material(conn, material_id, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


# ── BOM Items ────────────────────────────────────────────────────────────────

@router.get("/master-data/bom-items", dependencies=[Depends(require_authenticated_in_production)])
def md_list_bom_items(sku_id: str | None = Query(default=None)) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": master_data.list_bom_items(conn, sku_id=sku_id)})


@router.post("/master-data/bom-items")
def md_create_bom_item(body: BomItemReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.upsert_bom_item(conn, body.model_dump(), actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("INVALID_REFERENCE", str(exc), 422)


@router.delete("/master-data/bom-items/{sku_id}/{material_id}")
def md_delete_bom_item(sku_id: str, material_id: str, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.delete_bom_item(conn, sku_id, material_id, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


# ── Unit Conversions ─────────────────────────────────────────────────────────

@router.get("/master-data/unit-conversions", dependencies=[Depends(require_authenticated_in_production)])
def md_list_unit_conversions(sku_id: str | None = Query(default=None)) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok({"items": master_data.list_unit_conversions(conn, sku_id=sku_id)})


@router.post("/master-data/unit-conversions")
def md_upsert_unit_conversion(body: UnitConversionReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.upsert_unit_conversion(conn, body.model_dump(), actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


@router.delete("/master-data/unit-conversions/{sku_id}/{unit_name}")
def md_delete_unit_conversion(sku_id: str, unit_name: str, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(master_data.delete_unit_conversion(conn, sku_id, unit_name, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("MASTER_DATA_ERROR", str(exc), 422)


# ── Canonical Pack Import & AI Onboarding Helpers ────────────────────────────

@router.post("/master-data/import-canonical")
def md_import_canonical(body: CanonicalImportReq, user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES))) -> Any:
    try:
        with db_session() as conn:
            return ok(ingestion.ingest_canonical_enterprise_pack(conn, body.payload, actor=str(user.get("display_name") or "数据管理员")))
    except ValueError as exc:
        return err("CANONICAL_IMPORT_ERROR", str(exc), 422)


@router.post("/onboarding/analyze-materials")
def onboarding_analyze_materials_api(
    body: AnalyzeMaterialsReq,
    _user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES)),
) -> Any:
    with db_read_session() as conn:
        return ok(
            onboarding_wizard.analyze_onboarding_materials(
                conn,
                policy_text=body.policy_text,
                sample_headers=body.sample_headers,
                sample_rows=body.sample_rows,
            )
        )


@router.post("/onboarding/ai-analyze-profile")
def onboarding_ai_analyze_profile_api(
    body: AnalyzeMaterialsReq,
    _user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES)),
) -> Any:
    with db_read_session() as conn:
        return ok(
            onboarding_wizard.analyze_onboarding_materials(
                conn,
                policy_text=body.policy_text,
                sample_headers=body.sample_headers,
                sample_rows=body.sample_rows,
            )
        )


class EnterpriseProfileReq(BaseModel):
    enterprise_name: str = ""
    as_of_date: str = ""
    industry_pack_id: str = ""
    base_uom: str = ""


@router.post("/onboarding/enterprise-profile")
def onboarding_enterprise_profile_api(
    body: EnterpriseProfileReq,
    user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES)),
) -> Any:
    with db_session() as conn:
        return ok(
            onboarding_wizard.apply_onboarding_answers(
                conn,
                enterprise_name=body.enterprise_name,
                as_of_date=body.as_of_date,
                industry_pack_id=body.industry_pack_id,
                base_uom=body.base_uom,
                current_step=1,
                actor=str(user.get("display_name") or "数据管理员"),
            )
        )


@router.get("/onboarding/health-check")
def onboarding_health_check_api() -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(onboarding_wizard.get_onboarding_health_check(conn))


class IndustryPackRegisterReq(BaseModel):
    pack: dict[str, Any]


@router.get("/config-center/industry-packs/custom", dependencies=[Depends(require_authenticated_in_production)])
def list_custom_industry_packs_api() -> dict[str, Any]:
    from backend.app.core import industry_packs

    with db_read_session() as conn:
        all_packs = industry_packs.get_all_packs(conn)
        custom = {k: v for k, v in all_packs.items() if k not in industry_packs.INDUSTRY_PACKS}
        return ok({"items": list(custom.values()), "all_pack_ids": list(all_packs.keys())})


@router.post("/config-center/industry-packs/custom")
def create_custom_industry_pack_api(
    body: IndustryPackRegisterReq,
    user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES)),
) -> Any:
    from backend.app.core import industry_packs

    try:
        with db_session() as conn:
            return ok(
                industry_packs.register_custom_industry_pack(
                    conn, body.pack, actor=str(user.get("display_name") or "数据管理员")
                )
            )
    except ValueError as exc:
        return err("INDUSTRY_PACK_ERROR", str(exc), 422)


@router.post("/platform/industry-packs/register")
def register_industry_pack_api(
    body: IndustryPackRegisterReq,
    user: dict[str, Any] = Depends(require_roles(*_MASTER_WRITE_ROLES)),
) -> Any:
    from backend.app.core import industry_packs

    try:
        with db_session() as conn:
            return ok(
                industry_packs.register_custom_industry_pack(
                    conn, body.pack, actor=str(user.get("display_name") or "数据管理员")
                )
            )
    except ValueError as exc:
        return err("INDUSTRY_PACK_ERROR", str(exc), 422)
