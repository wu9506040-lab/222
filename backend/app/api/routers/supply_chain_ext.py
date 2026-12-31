"""Wave 4B 供应链与资源扩展路由（M3/M4/M8/M9/M10/M11/M15/M16/M17）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import ROLE_ALL_OPERATORS, require_roles, trusted_actor_name
from backend.app.api.deps import ok
from backend.app.db.connection import db_session
from backend.app.services import plant_resources_mfg, supply_chain_channel

router = APIRouter(prefix="/supply-chain-ext", tags=["supply-chain-ext"])


# ── M3: 经销商渠道库存与压货预警 ─────────────────────────────────────────────
class DealerChannelPayload(BaseModel):
    dealer_code: str
    dealer_name: str = ""
    region: str = "华南区"
    channel: str = "区域总代"
    sku_id: str
    channel_on_hand_qty: float = Field(..., ge=0.0)
    sell_in_30d_qty: float = Field(..., ge=0.0)
    sell_out_30d_qty: float = Field(..., ge=0.0)


@router.get("/dealer-channel")
def get_dealer_channel_api() -> dict:
    with db_session() as conn:
        return ok(supply_chain_channel.get_dealer_channel_board(conn))


@router.post("/dealer-channel")
def upsert_dealer_channel_api(
    payload: DealerChannelPayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(supply_chain_channel.upsert_dealer_channel_inventory(
                conn,
                dealer_code=payload.dealer_code,
                dealer_name=payload.dealer_name,
                region=payload.region,
                channel=payload.channel,
                sku_id=payload.sku_id,
                channel_on_hand_qty=payload.channel_on_hand_qty,
                sell_in_30d_qty=payload.sell_in_30d_qty,
                sell_out_30d_qty=payload.sell_out_30d_qty,
                actor=trusted_actor_name(_user),
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M4: 促销全生命周期 ───────────────────────────────────────────────────────
class PromoLifecyclePayload(BaseModel):
    campaign_name: str
    channel: str = "全渠道"
    sku_id: str
    start_date: str
    end_date: str
    discount_pct: float = Field(15.0, ge=0.0, le=90.0)
    price_elasticity: float = Field(1.8, ge=0.1, le=10.0)
    baseline_qty: float = Field(..., gt=0.0)
    prebuild_weeks: int = Field(2, ge=0, le=12)
    post_promo_dip_pct: float = Field(20.0, ge=0.0, le=80.0)
    gift_sku_id: str = ""
    gift_ratio: float = Field(0.0, ge=0.0, le=2.0)
    notes: str = ""


@router.get("/promo-lifecycle")
def get_promo_lifecycle_api() -> dict:
    with db_session() as conn:
        return ok(supply_chain_channel.get_promo_lifecycle_board(conn))


@router.post("/promo-lifecycle")
def create_promo_lifecycle_api(
    payload: PromoLifecyclePayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(supply_chain_channel.create_promo_lifecycle_campaign(
                conn,
                campaign_name=payload.campaign_name,
                channel=payload.channel,
                sku_id=payload.sku_id,
                start_date=payload.start_date,
                end_date=payload.end_date,
                discount_pct=payload.discount_pct,
                price_elasticity=payload.price_elasticity,
                baseline_qty=payload.baseline_qty,
                prebuild_weeks=payload.prebuild_weeks,
                post_promo_dip_pct=payload.post_promo_dip_pct,
                gift_sku_id=payload.gift_sku_id,
                gift_ratio=payload.gift_ratio,
                notes=payload.notes,
                actor=trusted_actor_name(_user),
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M8: 模具/规格件管理 ──────────────────────────────────────────────────────
class MoldUpdatePayload(BaseModel):
    mold_id: str
    add_shots: int = Field(0, ge=0)
    reset_maintenance: bool = False


@router.get("/molds")
def get_molds_api() -> dict:
    with db_session() as conn:
        return ok(plant_resources_mfg.get_tooling_molds_board(conn))


@router.post("/molds/record")
def record_mold_api(
    payload: MoldUpdatePayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(plant_resources_mfg.record_mold_shots_or_maintenance(
                conn,
                mold_id=payload.mold_id,
                add_shots=payload.add_shots,
                reset_maintenance=payload.reset_maintenance,
                actor=trusted_actor_name(_user),
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M9: 人力技能认证与排班约束 ───────────────────────────────────────────────
class LaborSkillPayload(BaseModel):
    line_code: str
    skill_code: str
    skill_name: str
    required_per_shift: int = Field(2, ge=1)
    certified_headcount: int = Field(2, ge=0)
    shift_pattern: str = "两班倒"
    notes: str = ""


@router.get("/labor-skills")
def get_labor_skills_api() -> dict:
    with db_session() as conn:
        return ok(plant_resources_mfg.get_labor_skills_board(conn))


@router.post("/labor-skills")
def upsert_labor_skill_api(
    payload: LaborSkillPayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(plant_resources_mfg.upsert_labor_skill(
                conn,
                line_code=payload.line_code,
                skill_code=payload.skill_code,
                skill_name=payload.skill_name,
                required_per_shift=payload.required_per_shift,
                certified_headcount=payload.certified_headcount,
                shift_pattern=payload.shift_pattern,
                notes=payload.notes,
                actor=trusted_actor_name(_user),
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M10: 能源/公用工程峰谷电与蒸汽/冷机上限 ──────────────────────────────────
class UtilityUpdatePayload(BaseModel):
    utility_id: str
    max_concurrent_capacity: float = Field(..., gt=0.0)
    current_peak_load: float = Field(..., ge=0.0)
    peak_tariff_yuan: float = Field(..., ge=0.0)
    valley_tariff_yuan: float = Field(..., ge=0.0)


@router.get("/utilities")
def get_utilities_api() -> dict:
    with db_session() as conn:
        return ok(plant_resources_mfg.get_utility_constraints_board(conn))


@router.put("/utilities")
def update_utility_api(
    payload: UtilityUpdatePayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(plant_resources_mfg.update_utility_constraint(
                conn,
                utility_id=payload.utility_id,
                max_concurrent_capacity=payload.max_concurrent_capacity,
                current_peak_load=payload.current_peak_load,
                peak_tariff_yuan=payload.peak_tariff_yuan,
                valley_tariff_yuan=payload.valley_tariff_yuan,
                actor=trusted_actor_name(_user),
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M11: 供应商分级、MOQ/阶梯价与交期波动 ────────────────────────────────────
class SupplierTierPayload(BaseModel):
    material_id: str
    material_name: str = ""
    supplier_code: str
    supplier_name: str
    tier_role: str = "主供"
    quota_split_pct: float = Field(70.0, ge=0.0, le=100.0)
    moq_qty: float = Field(500.0, ge=0.0)
    tier1_price: float = Field(..., gt=0.0)
    tier2_price: float = Field(..., gt=0.0)
    tier3_price: float = Field(..., gt=0.0)
    avg_lead_days: float = Field(7.0, ge=0.0)
    lead_time_std_days: float = Field(1.5, ge=0.0)


@router.get("/suppliers")
def get_suppliers_api() -> dict:
    with db_session() as conn:
        return ok(supply_chain_channel.get_supplier_sourcing_board(conn))


@router.get("/suppliers/quote")
def quote_supplier_api(material_id: str, order_qty: float = 3000.0) -> dict:
    try:
        with db_session() as conn:
            return ok(supply_chain_channel.quote_supplier_tier_price(
                conn, material_id=material_id, order_qty=order_qty
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/suppliers")
def upsert_supplier_api(
    payload: SupplierTierPayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(supply_chain_channel.upsert_supplier_sourcing_tier(
                conn,
                material_id=payload.material_id,
                material_name=payload.material_name,
                supplier_code=payload.supplier_code,
                supplier_name=payload.supplier_name,
                tier_role=payload.tier_role,
                quota_split_pct=payload.quota_split_pct,
                moq_qty=payload.moq_qty,
                tier1_price=payload.tier1_price,
                tier2_price=payload.tier2_price,
                tier3_price=payload.tier3_price,
                avg_lead_days=payload.avg_lead_days,
                lead_time_std_days=payload.lead_time_std_days,
                actor=trusted_actor_name(_user),
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M15: 联副产品/返工与损耗率 ───────────────────────────────────────────────
class CoproductRulePayload(BaseModel):
    main_sku_id: str
    coproduct_code: str
    coproduct_name: str
    rule_type: str = "可返工回用"
    output_ratio_pct: float = Field(4.0, ge=0.0, le=100.0)
    rework_recovery_pct: float = Field(80.0, ge=0.0, le=100.0)
    scrap_loss_pct: float = Field(1.0, ge=0.0, le=100.0)
    unit_value_yuan: float = Field(0.0, ge=0.0)
    notes: str = ""


@router.get("/coproduct-rework")
def get_coproduct_rework_api() -> dict:
    with db_session() as conn:
        return ok(plant_resources_mfg.get_coproduct_rework_board(conn))


@router.post("/coproduct-rework")
def create_coproduct_rework_api(
    payload: CoproductRulePayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(plant_resources_mfg.create_coproduct_rework_rule(
                conn,
                main_sku_id=payload.main_sku_id,
                coproduct_code=payload.coproduct_code,
                coproduct_name=payload.coproduct_name,
                rule_type=payload.rule_type,
                output_ratio_pct=payload.output_ratio_pct,
                rework_recovery_pct=payload.rework_recovery_pct,
                scrap_loss_pct=payload.scrap_loss_pct,
                unit_value_yuan=payload.unit_value_yuan,
                notes=payload.notes,
                actor=trusted_actor_name(_user),
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M16: 多工厂/多仓调拨与在途库存 ───────────────────────────────────────────
class InterPlantTransferPayload(BaseModel):
    from_factory: str
    to_factory: str
    sku_id: str
    transfer_qty: float = Field(..., gt=0.0)
    lead_time_days: int = Field(2, ge=1, le=30)
    freight_per_unit_yuan: float = Field(1.8, ge=0.0)
    min_shipment_qty: float = Field(200.0, ge=0.0)
    notes: str = ""


@router.get("/transfers")
def get_transfers_api() -> dict:
    with db_session() as conn:
        return ok(supply_chain_channel.get_inter_plant_transfers_board(conn))


@router.post("/transfers")
def create_transfer_api(
    payload: InterPlantTransferPayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(supply_chain_channel.create_inter_plant_transfer(
                conn,
                from_factory=payload.from_factory,
                to_factory=payload.to_factory,
                sku_id=payload.sku_id,
                transfer_qty=payload.transfer_qty,
                lead_time_days=payload.lead_time_days,
                freight_per_unit_yuan=payload.freight_per_unit_yuan,
                min_shipment_qty=payload.min_shipment_qty,
                notes=payload.notes,
                actor=trusted_actor_name(_user),
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/transfers/{transfer_id}/receive")
def receive_transfer_api(
    transfer_id: str,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(supply_chain_channel.receive_inter_plant_transfer(
                conn, transfer_id=transfer_id, actor=trusted_actor_name(_user)
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M17: 委外加工 / OEM 代工 ─────────────────────────────────────────────────
class SubcontractPayload(BaseModel):
    vendor_code: str
    vendor_name: str
    sku_id: str
    supply_mode: str = "客供主料"
    plan_qty: float = Field(..., gt=0.0)
    unit_process_fee_yuan: float = Field(3.5, ge=0.0)
    monthly_cap_qty: float = Field(20000.0, gt=0.0)
    due_date: str
    notes: str = ""


@router.get("/subcontract")
def get_subcontract_api() -> dict:
    with db_session() as conn:
        return ok(supply_chain_channel.get_subcontract_board(conn))


@router.post("/subcontract")
def create_subcontract_api(
    payload: SubcontractPayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(supply_chain_channel.create_subcontract_order(
                conn,
                vendor_code=payload.vendor_code,
                vendor_name=payload.vendor_name,
                sku_id=payload.sku_id,
                supply_mode=payload.supply_mode,
                plan_qty=payload.plan_qty,
                unit_process_fee_yuan=payload.unit_process_fee_yuan,
                monthly_cap_qty=payload.monthly_cap_qty,
                due_date=payload.due_date,
                notes=payload.notes,
                actor=trusted_actor_name(_user),
            ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
