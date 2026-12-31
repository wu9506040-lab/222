"""Wave 4C 经营与合规扩展路由（M18/M19/M22/M23/M24/M25）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.app.api.auth_guard import ROLE_ALL_OPERATORS, require_roles, trusted_actor_name
from backend.app.api.deps import ok
from backend.app.db.connection import db_session
from backend.app.services import enterprise_ext_models

router = APIRouter(prefix="/enterprise-ext", tags=["enterprise-ext"])


# ── M18: 质量检验与 MRB 闭环 ─────────────────────────────────────────────────
class MrbDecisionPayload(BaseModel):
    mrb_disposition: str
    root_cause_8d: str = ""


@router.get("/quality-mrb")
def get_quality_mrb_api() -> dict:
    with db_session() as conn:
        return ok(enterprise_ext_models.get_quality_mrb_board(conn))


@router.post("/quality-mrb/{mrb_id}/decide")
def decide_quality_mrb_api(
    mrb_id: str,
    payload: MrbDecisionPayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(
                enterprise_ext_models.decide_quality_mrb(
                    conn,
                    mrb_id=mrb_id,
                    mrb_disposition=payload.mrb_disposition,
                    root_cause_8d=payload.root_cause_8d,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M19: 财务标准成本 vs 实际成本差异 ────────────────────────────────────────
class CostUpdatePayload(BaseModel):
    sku_id: str
    actual_unit_cost: float = Field(..., gt=0.0)
    selling_price_yuan: float = Field(..., gt=0.0)


@router.get("/cost-variance")
def get_cost_variance_api() -> dict:
    with db_session() as conn:
        return ok(enterprise_ext_models.get_cost_variance_board(conn))


@router.put("/cost-variance")
def update_cost_variance_api(
    payload: CostUpdatePayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(
                enterprise_ext_models.update_sku_actual_cost(
                    conn,
                    sku_id=payload.sku_id,
                    actual_unit_cost=payload.actual_unit_cost,
                    selling_price_yuan=payload.selling_price_yuan,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M22: NPI 新品爬坡与 EOL 退市切换 ─────────────────────────────────────────
class NpiEolPayload(BaseModel):
    lifecycle_type: str = "NPI新品"
    sku_id: str
    sku_name: str = ""
    replacement_sku_id: str = ""
    milestone_date: str = ""
    ramp_up_pct_w1: float = Field(30.0, ge=0.0, le=100.0)
    trial_yield_pct: float = Field(92.0, ge=0.0, le=100.0)
    initial_launch_qty: float = Field(2000.0, ge=0.0)
    eol_remaining_mat_yuan: float = Field(0.0, ge=0.0)
    notes: str = ""


@router.get("/npi-eol")
def get_npi_eol_api() -> dict:
    with db_session() as conn:
        return ok(enterprise_ext_models.get_npi_eol_board(conn))


@router.post("/npi-eol")
def create_npi_eol_api(
    payload: NpiEolPayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(
                enterprise_ext_models.create_npi_eol_item(
                    conn,
                    lifecycle_type=payload.lifecycle_type,
                    sku_id=payload.sku_id,
                    sku_name=payload.sku_name,
                    replacement_sku_id=payload.replacement_sku_id,
                    milestone_date=payload.milestone_date,
                    ramp_up_pct_w1=payload.ramp_up_pct_w1,
                    trial_yield_pct=payload.trial_yield_pct,
                    initial_launch_qty=payload.initial_launch_qty,
                    eol_remaining_mat_yuan=payload.eol_remaining_mat_yuan,
                    notes=payload.notes,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M23: 物流发运装车配载与温区 ──────────────────────────────────────────────
@router.get("/logistics-loads")
def get_logistics_loads_api() -> dict:
    with db_session() as conn:
        return ok(enterprise_ext_models.get_logistics_loads_board(conn))


@router.post("/logistics-loads/{load_id}/dispatch")
def dispatch_logistics_load_api(
    load_id: str,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(
                enterprise_ext_models.dispatch_logistics_load(
                    conn, load_id=load_id, actor=trusted_actor_name(_user)
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M24: 设备预防性维护 PM 与关键备件 ────────────────────────────────────────
class EquipPmCompletePayload(BaseModel):
    restock_spares: int = Field(0, ge=0)


@router.get("/equipment-pm")
def get_equipment_pm_api() -> dict:
    with db_session() as conn:
        return ok(enterprise_ext_models.get_equipment_pm_board(conn))


@router.post("/equipment-pm/{equip_id}/complete")
def complete_equipment_pm_api(
    equip_id: str,
    payload: EquipPmCompletePayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(
                enterprise_ext_models.complete_equipment_pm(
                    conn,
                    equip_id=equip_id,
                    restock_spares=payload.restock_spares,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── M25: ESG 碳足迹与合规证照 ────────────────────────────────────────────────
class EsgCarbonPayload(BaseModel):
    factory_code: str
    period_month: str
    scope1_gas_tco2e: float = Field(..., ge=0.0)
    scope2_elec_tco2e: float = Field(..., ge=0.0)
    output_k_cases: float = Field(..., gt=0.0)
    green_power_pct: float = Field(0.0, ge=0.0, le=100.0)


@router.get("/esg-carbon")
def get_esg_carbon_api() -> dict:
    with db_session() as conn:
        return ok(enterprise_ext_models.get_esg_carbon_board(conn))


@router.post("/esg-carbon")
def upsert_esg_carbon_api(
    payload: EsgCarbonPayload,
    _user: dict = Depends(require_roles(ROLE_ALL_OPERATORS)),
) -> dict:
    try:
        with db_session() as conn:
            return ok(
                enterprise_ext_models.upsert_esg_carbon_record(
                    conn,
                    factory_code=payload.factory_code,
                    period_month=payload.period_month,
                    scope1_gas_tco2e=payload.scope1_gas_tco2e,
                    scope2_elec_tco2e=payload.scope2_elec_tco2e,
                    output_k_cases=payload.output_k_cases,
                    green_power_pct=payload.green_power_pct,
                    actor=trusted_actor_name(_user),
                )
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
