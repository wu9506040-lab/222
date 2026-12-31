"""APS 工单调度路由请求体模型（从 aps_ops.py 抽离）。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class WorkOrderMoveReq(BaseModel):
    new_line_code: str | None = None
    new_due_date: str | None = None
    new_priority: str | None = None
    factory: str = "all"
    horizon_days: int = 14
    actor: str = "排程员"


class ApsCreateWorkOrderReq(BaseModel):
    is_new_sku: bool = False
    sku_id: str = ""
    new_sku_name: str = ""
    category: str = ""
    line_code: str = ""
    copy_from_sku_id: str = ""
    qty: float = Field(..., gt=0)
    due_date: str
    priority: str = "高"
    actor: str = "排程主管"


class ApsBatchMoveReq(BaseModel):
    mo_ids: list[str]
    new_line_code: str | None = None
    new_due_date: str | None = None
    new_priority: str | None = None
    actor: str = "排程主管"


class WoInterventionReq(BaseModel):
    action: str
    new_eta_date: str = ""
    donor_mo_id: str = ""
    material_id: str = ""
    split_qty: float = 0.0
    overtime_hours: int = 0
    reason: str = ""
    factory: str = "all"
    actor: str = "排程员"


class DragMoveWoReq(BaseModel):
    target_line_code: str
    target_start_date: str
    target_due_date: str | None = None
    target_start_hour: float | None = Field(default=None, ge=0.0, le=16.0)
    factory: str = "all"
    actor: str = "排程员"


class WoQtyLockReq(BaseModel):
    new_qty: float | None = Field(default=None, gt=0)
    is_locked: bool | None = None
    factory: str = "all"
    actor: str = "排程员"


class ManagedWoCreateReq(BaseModel):
    sku_id: str
    line_code: str = ""
    qty: float = Field(..., gt=0)
    due_date: str
    priority: str = "高"
    is_urgent_insert: bool = False
    pinned_start_date: str = ""
    factory: str = "all"
    actor: str = "排程员"


class WoSplitReq(BaseModel):
    split_qty: float = Field(..., gt=0)
    target_line_code: str = ""
    target_due_date: str = ""
    factory: str = "all"
    actor: str = "排程员"


class WoMergeReq(BaseModel):
    mo_ids: list[str]
    target_due_date: str = ""
    factory: str = "all"
    actor: str = "排程员"


class ShortageAllocReq(BaseModel):
    sku_id: str
    allocations: list[dict[str, Any]]
    factory: str = "all"
    actor: str = "排程员"


class ApsUndoReq(BaseModel):
    snapshot_id: str | None = None
    factory: str = "all"
    actor: str = "排程员"


class UnfreezeWoReq(BaseModel):
    reason: str
    factory: str = "all"
    horizon_days: int = Field(default=14, ge=3, le=60)
    actor: str = ""


class SmartBatchingApplyReq(BaseModel):
    factory: str = "all"
    horizon_days: int = 14
    apply_absorptions: bool = True
    apply_splits: bool = True
    apply_campaigns: bool = True
    actor: str = "智能排程引擎"


class WoOverlapReq(BaseModel):
    overlap_ratio: float | None = None
    station_slot: int | None = None
    manual_override_note: str | None = None
    factory: str = "all"
    actor: str = "排程员"


class PartialDeliveryReq(BaseModel):
    first_batch_qty: float
    backorder_due_date: str
    reason: str = ""
    factory: str = "all"
    actor: str = "排程员"


class ConsolidateBatchesReq(BaseModel):
    factory: str = "all"
    merge_window_days: int = Field(default=7, ge=1, le=21)
    min_batch_qty: float = Field(default=800.0, ge=0.0, le=50000.0)
    top_up_small: bool = True
    actor: str = "计划员"


class FirmPlannedOrdersReq(BaseModel):
    mo_ids: list[str] | None = None
    factory: str = "all"
    horizon_days: int = Field(default=30, ge=14, le=90)
    actor: str = "排程主管"
