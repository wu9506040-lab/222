"""统一共享计划策略中心 V4.0（明确分层：L1 通用制造计划内核 + L2 食品快消行业配置包 + 行业开箱模板）。

架构分层：
- **L1 通用制造计划内核（行业无关）**：
  1. 三段时界与展望期（需求时界 DTF / 计划时界 PTF / 排程冻结期 / 展望期）
  2. 需求冲销与安全水位（实单冲销模式 / 安全库存天数 / 物流前置期 / 防抖死区）
  3. 批量成型与分层投放（L4L/FOQ/POQ / MOQ / 整锅倍数 / 工艺损耗 / 投放窗）
  4. 多线选线策略权重（最快交付 / 最低换产 / 最低成本 / 负载均衡 + 多工位并发开关）
  5. 资源班次与齐套宽限（标准单班工时 / 隐式加班开关 / 加班费率 / 替代料与 ETA 门禁 / 宽限期）
- **L2 食品快消行业配置包（可替换行业插槽）**：
  6. 食品效期与 FEFO 策略（商超剩余保质期允收红线 / FEFO 先进先出 / 跨仓调拨优先）
  7. 口味过敏原 CIP 矩阵与多工序质检静置（多工序串联开关 / 质检冷却静置缓冲 / 过敏原 CIP 深洗 / 同品类快换）

改一处，自动联动同步至 gov_policies / aps_constraints / changeover_matrix / sku_routings / system_kv，
并清空排程缓存，全链路负荷测算与排产工时即时生效。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso
from backend.app.db.repositories import mfg_engineering_repo
from backend.app.db.repositories import platform_ops_repo
import logging
_LOG = logging.getLogger(__name__)

DEFAULT_POLICY: dict[str, Any] = {
    "template_code": "fmcg_standard",
    "template_name": "食品快消标准模板（默认）",
    # --- L0 企业工作流与交互治理 ---
    "aps_edit_mode": "protected_with_override",  # strict_sandbox | protected_with_override | direct_edit
    "sandbox_auto_navigate_aps": True,
    "default_regenerate_mode": "keep_locked",  # keep_locked | clear_manual | sync_demand_full
    "enable_ss_borrow_pool": True,
    "warehouse_mode": "auto",  # auto | multi_drp | single
    "primary_unit": "箱",  # 箱 | 件 | 托 | 套 | 瓶
    # --- L1 通用制造计划内核 ---
    "demand_time_fence_days": 7,
    "planning_time_fence_days": 21,
    "freeze_mode": "hybrid",  # fixed_days | order_status | hybrid
    "freeze_days": 3,
    "allow_freeze_gap_insert": False,
    "aps_horizon_days": 14,
    "consumption_mode": "max_consume",  # max_consume | order_only_dtf
    "default_safety_stock_days": 7.0,
    "default_transit_lead_days": 2,
    "safety_stock_deadband_pct": 15.0,
    "lot_sizing_rule": "FOQ",  # L4L | FOQ | POQ
    "lot_multiple_cases": 50,
    "moq_cases": 200,
    "process_scrap_pct": 2.0,
    "wo_release_fence_days": 7,
    "line_selection_strategy": "fastest_delivery",  # fastest_delivery | lowest_changeover | lowest_cost | load_balance
    "line_weight_delivery": 0.45,
    "line_weight_changeover": 0.25,
    "line_weight_cost": 0.15,
    "line_weight_balance": 0.15,
    "parallel_stations_enabled": True,
    "default_shift_hours": 8.0,
    "allow_implicit_baseline_overtime": False,
    "overtime_cost_per_hour": 1240.0,
    "enable_alternate_substitution": True,
    "eta_driven_earliest_start": True,
    "schedule_grace_days": 1,
    "urgent_order_priority_reservation": True,
    # --- L2 行业特性可插拔配置包 ---
    "enable_shelf_life_control": True,
    "shelf_life_acceptance_ratio": 0.333,
    "channel_shelf_life_ka_pct": 67,
    "channel_shelf_life_ecom_pct": 50,
    "channel_shelf_life_clearance_pct": 33,
    "fefo_enabled": True,
    "prefer_drp_transfer": True,
    "changeover_mode": "allergen_cip",  # allergen_cip | color_scent_clean | mold_tooling | none
    "hold_stage_label": "冷却/质检静置",
    "multi_stage_enabled": True,
    "qc_hold_hours_default": 1.5,
    "allergen_cip_minutes": 45,
    "standard_changeover_minutes": 15,
    # --- V8 核心主闭环企业可配置项（预测规则 / 库存策略 / 质检放行） ---
    "order_consume_window_days": 7,
    "promo_cannibalization_pct": 12.0,
    "cold_start_enabled": True,
    "cold_start_analog_source": "same_category",
    "cold_start_min_weeks": 8,
    "dynamic_safety_stock_enabled": False,
    "safety_stock_service_level_pct": 95.0,
    "safety_stock_lead_time_cv_pct": 20.0,
    "peak_prebuild_weeks": 6,
    "peak_prebuild_uplift_pct": 15.0,
    "fg_qa_hold_hours": 4.0,
    "raw_qa_hold_hours": 2.0,
    # --- V9 单一数据源补齐：原先散落在治理开关/约束表/多处模板的计划参数 ---
    "shadow_mode": False,
    "recon_breaker_enabled": True,
    "recon_breaker_threshold_pct": 0.5,
    "dirty_data_sla_hours": 4.0,
    "demand_lock_weekly": True,
    "overtime_hours_cap": 2.0,
    "allow_weekend_overtime": False,
    "weekend_overtime_cap_hours": 4.0,
    "subcontract_cost_per_case": 40.0,
    "delay_cost_per_case": 7.5,
    "extra_shift_hours_per_day": 4.0,
    "extra_shift_weekly_cost": 8500.0,
    "changeover_downtime_cost_per_hour": 380.0,
    # --- v15.1 Stage 2 / WP-02: Plan Branch 触发防抖、反向产能门槛与治理参数 ---
    "branch_forecast_deadband_pct": 1.0,
    "branch_ss_deadband_cases": 20.0,
    "reverse_gap_min_trigger_cases": 50.0,
    "branch_archive_days": 90,
    "reverse_cap_options_order": "overtime,subcontract,transfer,delay",
    # --- v15.1 Stage 3 / WP-04 & WP-05: 模型安全库存与运行时保质期/FEFO 策略 ---
    "ss_sl_a_pct": 95.0,
    "ss_sl_b_pct": 90.0,
    "ss_sl_c_pct": 85.0,
    "ss_shelf_buffer_days": 2,
    "ss_error_lookback_weeks": 12,
    "ss_manual_default_ttl_days": 30,
    "ss_recompute_deadband_pct": 5.0,
    "in_transit_buffer_days_ambient": 1,
    "in_transit_buffer_days_cold": 2,
    "in_transit_buffer_days_qms": 2,
    "near_expiry_warn_days": 30,
    "near_expiry_critical_days": 15,
    "aps_shelf_life_soft_penalty": 5000,
    # --- v15.1 Stage 4 / WP-06 & WP-07: 零魔法数字与一屏配置全量外置 ---
    "shift_start_hhmm": "08:00",
    "shift_end_hhmm": "20:00",
    "work_days_per_week": 6,
    "daily_overtime_cap_hours": 2.0,
    "freeze_unlock_roles": "管理层,排程主管",
    "weather_temp_delta_trigger_c": 3.0,
    "factor_backtest_min_wape_gain_pct": 0.5,
    "factor_backtest_window_weeks": 8,
    "changeover_light_min": 15.0,
    "cip_deep_clean_min": 45.0,
    "role_mask_financial_for_scheduler": False,
    "ai_allow_draft_branch": True,
    "default_display_unit": "万箱",
    # --- v15.2 工业级升级：DDMRP 三色安全带、动态拆批、绿区缓冲吸收与跨线同工艺拼单 ---
    "ddmrp_red_zone_ratio": 0.55,
    "ddmrp_green_cycle_days": 5.0,
    "enable_dynamic_lot_split": True,
    "min_split_qty_cases": 200,
    "enable_green_buffer_absorption": True,
    "enable_cross_line_campaign": True,
    # --- Pillar 1 单一真值底座：同工艺跨线负载均衡与系统性偏差自动纠偏 ---
    "enable_alt_line_balancing": True,
    "allow_cross_factory_balancing": False,
    "enable_bias_auto_correction": False,
    "bias_trigger_threshold_pct": 5.0,
    "bias_damping_ratio": 0.5,
}

# 全站唯一行业默认预设：仅作为「一键帮填默认规则值」的快捷助手，所有字段仍写入同一份 planning_policies 单一权威存储
INDUSTRY_TEMPLATES: dict[str, dict[str, Any]] = {
    "fmcg_standard": {
        "template_code": "fmcg_standard",
        "template_name": "食品制造默认规则（开箱预设）",
        "description": "面向食品/快消/通用备货型工厂的开箱规则：D1–D3 冻结、效期允收红线与 FEFO、质检静置、过敏原 CIP、最快交付优先。套用后只是把默认值帮填进同一套规则，仍可逐项修改。",
        "highlights": ["D1–D3 冻结", "效期允收 + FEFO", "质检静置", "正班零加班基线"],
        "values": dict(DEFAULT_POLICY),
    },
}

# 面向计划员/厂长的业务分段（禁止 L0/L1/L2 等内部架构术语出现在界面）
POLICY_GROUPS: list[dict[str, Any]] = [
    {
        "group_key": "demand_forecast",
        "title": "需求预测与实单冲销",
        "subtitle": "决定未来需求怎么算：近期实单如何冲减预测、促销是否影响同品类其他品、新品如何冷启动",
        "fields": [
            {"key": "demand_time_fence_days", "label": "需求时界（实单主导天数）", "type": "int", "unit": "天", "min": 1, "max": 14, "help": "最近 N 天以客户实单为准，预测让位于实单。"},
            {"key": "planning_time_fence_days", "label": "计划时界（实单冲销预测天数）", "type": "int", "unit": "天", "min": 7, "max": 42, "help": "N 天内订单冲减对应周的预测数量。"},
            {"key": "consumption_mode", "label": "实单冲销口径", "type": "select", "help": "未来需求取实单与预测较大值，或时界内纯实单、之后回归预测。", "options": [
                {"value": "max_consume", "label": "取实单与预测较大值（防重复备货）"},
                {"value": "order_only_dtf", "label": "需求时界内纯实单，之后冲减预测"},
            ]},
            {"key": "order_consume_window_days", "label": "实单冲减窗口（V8 净需求）", "type": "int", "unit": "天", "min": 1, "max": 28, "help": "未来 N 天内已确认订单在净需求计算时直接扣减预测。"},
            {"key": "promo_cannibalization_pct", "label": "促销跨品蚕食比例", "type": "float", "unit": "%", "min": 0, "max": 80, "help": "某 SKU 做促销时，同品类兄弟 SKU 需求被虹吸的比例。"},
            {"key": "cold_start_enabled", "label": "启用新品类比冷启动", "type": "bool", "help": "历史数据不足的新品按同品类或指定类比品生成初始预测。"},
            {"key": "cold_start_min_weeks", "label": "新品历史周数阈值", "type": "int", "unit": "周", "min": 4, "max": 26, "help": "历史不足 N 周视为新品，走冷启动类比。"},
            {"key": "cold_start_analog_source", "label": "冷启动类比来源", "type": "text", "help": "same_category 表示同品类均值，也可填 sku:<编码> 指定类比单品。"},
        ],
    },
    {
        "group_key": "inventory_safety",
        "title": "库存安全水位与效期红线",
        "subtitle": "决定备多少安全库存、旺季提前备货节奏、成品/原料质检放行时长与保质期允收底线",
        "fields": [
            {"key": "default_safety_stock_days", "label": "默认安全库存覆盖天数", "type": "float", "unit": "天", "min": 0, "max": 30, "help": "静态安全库存水位；单品可在库存页单独覆盖。"},
            {"key": "default_transit_lead_days", "label": "物流运输前置天数", "type": "float", "unit": "天", "min": 0, "max": 14, "help": "跨仓调拨/到货默认在途天数。"},
            {"key": "safety_stock_deadband_pct", "label": "安全库存防抖死区", "type": "float", "unit": "%", "min": 5, "max": 30, "help": "库存相对安全线变动小于该比例时不触发补产与换线。"},
            {"key": "dynamic_safety_stock_enabled", "label": "启用动态安全库存", "type": "bool", "help": "按目标服务水平与交期波动动态计算安全库存，而不是固定天数。"},
            {"key": "safety_stock_service_level_pct", "label": "目标服务水平", "type": "float", "unit": "%", "min": 50, "max": 99.9, "help": "动态安全库存覆盖需求波动的置信水平，越高库存越厚。"},
            {"key": "safety_stock_lead_time_cv_pct", "label": "供应交期波动 CV", "type": "float", "unit": "%", "min": 0, "max": 100, "help": "来料/生产提前期的不稳定程度，越高需越多安全库存。"},
            {"key": "peak_prebuild_weeks", "label": "旺季提前备货窗口", "type": "int", "unit": "周", "min": 0, "max": 16, "help": "识别未来 N 周内峰值周并提前抬升备货水位。"},
            {"key": "peak_prebuild_uplift_pct", "label": "旺季备货水位抬升", "type": "float", "unit": "%", "min": 0, "max": 100, "help": "峰值周前安全库存抬高的比例。"},
            {"key": "enable_shelf_life_control", "label": "启用效期允收管控", "type": "bool", "help": "关闭后不校验剩余保质期（适合无保质期的离散制造）。"},
            {"key": "shelf_life_acceptance_ratio", "label": "默认客户效期允收红线（比例）", "type": "percent_ratio", "unit": "%", "min": 15, "max": 80, "help": "发货时要求剩余保质期 ≥ 总保质期的该比例；客户/渠道专属规则优先。"},
            {"key": "channel_shelf_life_ka_pct", "label": "商超/KA 渠道剩余效期红线", "type": "int", "unit": "%", "min": 30, "max": 90, "help": "低于该比例禁止发高端商超。"},
            {"key": "channel_shelf_life_ecom_pct", "label": "电商渠道剩余效期红线", "type": "int", "unit": "%", "min": 20, "max": 80, "help": "低于商超红线但高于该比例可转电商。"},
            {"key": "channel_shelf_life_clearance_pct", "label": "特通清仓红线", "type": "int", "unit": "%", "min": 10, "max": 70, "help": "跌破该比例只能特通/折扣清仓。"},
            {"key": "fefo_enabled", "label": "强制近效期先出（FEFO）", "type": "bool", "help": "发货自动优先扣减最早到期的已放行批次。"},
            {"key": "prefer_drp_transfer", "label": "补产前优先评估跨仓调拨", "type": "bool", "help": "缺货时先看其他仓能否调拨，再决定是否开新工单。"},
            {"key": "fg_qa_hold_hours", "label": "成品待检放行时长", "type": "float", "unit": "小时", "min": 0, "max": 72, "help": "完工入库后需待检的冻结时长，放行前不可发货。"},
            {"key": "raw_qa_hold_hours", "label": "原料待检放行时长", "type": "float", "unit": "小时", "min": 0, "max": 72, "help": "原料到货后需质检放行才能投入生产的时长。"},
        ],
    },
    {
        "group_key": "lot_release",
        "title": "净需求放大与工单投放",
        "subtitle": "决定净需求如何经最小起订量/整批倍数/损耗放大为建议工单，以及何时正式下达生产",
        "fields": [
            {"key": "lot_sizing_rule", "label": "批量成型规则", "type": "select", "help": "净需求按整批倍数取整，或逐批精准下达。", "options": [
                {"value": "FOQ", "label": "整锅/整托倍数向上取整"},
                {"value": "L4L", "label": "逐批按净需求精准下达"},
                {"value": "POQ", "label": "两周期合并减少换线"},
            ]},
            {"key": "moq_cases", "label": "最小起产量 (MOQ)", "type": "int", "unit": "箱", "min": 50, "max": 2000, "help": "低于该数量的需求会被抬升到最小起产批量。"},
            {"key": "lot_multiple_cases", "label": "整批倍数 (MPQ)", "type": "int", "unit": "箱", "min": 10, "max": 500, "help": "工单数量按该倍数向上取整。"},
            {"key": "process_scrap_pct", "label": "工艺损耗率", "type": "float", "unit": "%", "min": 0, "max": 15, "help": "为抵消生产损耗额外放大的投产量比例。"},
            {"key": "wo_release_fence_days", "label": "正式工单投放窗口", "type": "int", "unit": "天", "min": 3, "max": 14, "help": "N 天内的建议工单转为正式可排产工单。"},
            {"key": "enable_alternate_substitution", "label": "允许已审批替代料自动顶替", "type": "bool", "help": "主料缺货时可自动使用已审批替代料，不阻塞排产。"},
            {"key": "eta_driven_earliest_start", "label": "按原料到货/质检可用日约束开工", "type": "bool", "help": "缺料工单最早开工日不得早于原料预计可用日。"},
        ],
    },
    {
        "group_key": "scheduling_rules",
        "title": "排程冻结、工艺衔接与选线",
        "subtitle": "决定车间哪些天冻结不许改排、多工序如何衔接等待、换线/CIP 方式与自动选线偏好",
        "fields": [
            {"key": "freeze_mode", "label": "车间冻结方式", "type": "select", "help": "冻结期内已锁定工单不可拖拽改排。", "options": [
                {"value": "hybrid", "label": "混合冻结（按天窗口 + 已领料/锁单保护，推荐）"},
                {"value": "fixed_days", "label": "按固定日历天数硬冻结（D1–DN）"},
                {"value": "order_status", "label": "按工单执行状态冻结（仅锁已下达/开工单）"},
            ]},
            {"key": "freeze_days", "label": "车间冻结窗口（D1–DN）", "type": "int", "unit": "天", "min": 0, "max": 7, "help": "未来 N 天内禁止随意改排，保护已备料开工的工单。"},
            {"key": "allow_freeze_gap_insert", "label": "允许冻结期空闲产能槽插单", "type": "bool", "help": "开启后紧急订单可插入冻结期尚未被占用的空槽。"},
            {"key": "aps_horizon_days", "label": "有限产能排程展望期", "type": "int", "unit": "天", "min": 7, "max": 28, "help": "APS 默认排程与产能负荷计算覆盖的天数。"},
            {"key": "line_selection_strategy", "label": "多线自动选线偏好", "type": "select", "help": "自动决定由哪条产线承接工单。", "options": [
                {"value": "fastest_delivery", "label": "最快交付优先"},
                {"value": "lowest_changeover", "label": "最低换产/清洗优先"},
                {"value": "lowest_cost", "label": "最低制造/加班成本优先"},
                {"value": "load_balance", "label": "多产线负载均衡优先"},
            ]},
            {"key": "multi_stage_enabled", "label": "启用多工序串联排程", "type": "bool", "help": "前道加工 → 冷却/质检静置 → 后道包装按工艺路线串联。"},
            {"key": "qc_hold_hours_default", "label": "默认质检/冷却静置时长", "type": "float", "unit": "小时", "min": 0, "max": 8, "help": "前道完工到后道开工之间的最小静置等待。"},
            {"key": "changeover_mode", "label": "换线清洗方式", "type": "select", "help": "不同品类切换时的清洗隔离方式。", "options": [
                {"value": "allergen_cip", "label": "过敏原 CIP 深度清洗"},
                {"value": "color_scent_clean", "label": "色号/香型清罐"},
                {"value": "mold_tooling", "label": "换模调机"},
                {"value": "none", "label": "无需清洗"},
            ]},
            {"key": "schedule_grace_days", "label": "交期波动宽限期", "type": "int", "unit": "天", "min": 0, "max": 5, "help": "交期提前/延后在此范围内不视为红灯。"},
            {"key": "parallel_stations_enabled", "label": "启用多工位并发产能", "type": "bool", "help": "同一产线多包装工位可同时生产。"},
            {"key": "default_shift_hours", "label": "标准单班工时", "type": "float", "unit": "小时/天", "min": 6, "max": 16, "help": "新建产线与班次产能测算的默认单班工时。"},
            {"key": "urgent_order_priority_reservation", "label": "紧急订单优先预留产能", "type": "bool", "help": "急单插单时优先占用可用产能槽。"},
            {"key": "aps_edit_mode", "label": "排程人工干预保护级别", "type": "select", "help": "控制计划员能否直接改排生效排程。", "options": [
                {"value": "strict_sandbox", "label": "必须先沙箱推演再转正（最严格）"},
                {"value": "protected_with_override", "label": "冻结区保护 + 弹性区可改（推荐）"},
                {"value": "direct_edit", "label": "允许直接改排（敏捷模式）"},
            ]},
            {"key": "sandbox_auto_navigate_aps", "label": "开启沙箱自动跳转排程页", "type": "bool", "help": "点击事件推演后自动带到 APS 排产页。"},
            {"key": "default_regenerate_mode", "label": "重新生成排产时的默认方式", "type": "select", "help": "一键重排时如何处理手工锁定与锚点。", "options": [
                {"value": "keep_locked", "label": "保留手工锁定工单"},
                {"value": "clear_manual", "label": "清空手拖锚点后重排"},
                {"value": "sync_demand_full", "label": "按最新需求全量重排"},
            ]},
        ],
    },
    {
        "group_key": "overtime_cost",
        "title": "加班上限与成本参数",
        "subtitle": "车间加班红线与推演成本口径（排程、急单核算与经营推演共用同一份数值）",
        "fields": [
            {"key": "overtime_hours_cap", "label": "每日加班工时上限", "type": "float", "unit": "小时/天", "min": 0, "max": 8, "help": "单条产线每天最多允许加班的时长，超出需人工审批。"},
            {"key": "allow_weekend_overtime", "label": "允许周末/休息日加班", "type": "bool", "help": "关闭后非工作日只按调休/加班审批结果排产。"},
            {"key": "weekend_overtime_cap_hours", "label": "周末单日加班上限", "type": "float", "unit": "小时/日", "min": 0, "max": 12, "help": "非工作日单日最多可排的加班工时。"},
            {"key": "overtime_cost_per_hour", "label": "加班综合费率", "type": "float", "unit": "元/小时", "min": 200, "max": 5000, "help": "含人工与能耗的每小时加班成本。"},
            {"key": "changeover_downtime_cost_per_hour", "label": "换线/CIP 停机损失单价", "type": "float", "unit": "元/小时", "min": 0, "max": 5000, "help": "换线或 CIP 清洗停机每小时的产能机会损失，用于排产成本白盒与优化建议估值。"},
            {"key": "allow_implicit_baseline_overtime", "label": "允许基线隐式自动加班", "type": "bool", "help": "关闭时正班排满才需显式加班，保持基线加班成本为 0。"},
            {"key": "subcontract_cost_per_case", "label": "外协加工单价", "type": "float", "unit": "元/箱", "min": 0, "max": 500, "help": "产能不足时委托外协的单箱成本估算。"},
            {"key": "delay_cost_per_case", "label": "延交补偿单价", "type": "float", "unit": "元/箱", "min": 0, "max": 200, "help": "交期延误时给客户的折扣/补偿估算。"},
            {"key": "extra_shift_hours_per_day", "label": "增开夜班每日净增工时", "type": "float", "unit": "小时/天", "min": 1, "max": 12, "help": "开夜班方案可增加的每日可用工时。"},
            {"key": "extra_shift_weekly_cost", "label": "增开夜班每周增量成本", "type": "float", "unit": "元/周", "min": 0, "max": 50000, "help": "增开班组的周度固定增量成本。"},
        ],
    },
    {
        "group_key": "automation_governance",
        "title": "异常预警、对账熔断与自动化",
        "subtitle": "控制影子试运行、账实差异熔断、脏数据处置时限与自动补充安全库存",
        "fields": [
            {"key": "shadow_mode", "label": "影子试运行模式", "type": "bool", "help": "开启后照常计算并回测打分，但不向 MES/车间正式下发。"},
            {"key": "recon_breaker_enabled", "label": "启用账实差异熔断", "type": "bool", "help": "每日账实核对差异超过阈值时自动拦截下发。"},
            {"key": "recon_breaker_threshold_pct", "label": "账实差异熔断阈值", "type": "float", "unit": "%", "min": 0.1, "max": 5, "help": "ERP 账面与 WMS 实盘差异率超过该阈值触发熔断。"},
            {"key": "dirty_data_sla_hours", "label": "脏数据处置时限", "type": "float", "unit": "小时", "min": 1, "max": 48, "help": "隔离区异常行需在此时间内修正或忽略。"},
            {"key": "enable_ss_borrow_pool", "label": "启用安全库存借用池", "type": "bool", "help": "急单可临时借用安全库存并在后续补回。"},
            {"key": "warehouse_mode", "label": "多仓补货决策方式", "type": "select", "help": "决定缺货时调拨与补产的优先级。", "options": [
                {"value": "auto", "label": "自动比较调拨与补产"},
                {"value": "multi_drp", "label": "优先多仓 DRP 调拨"},
                {"value": "single", "label": "单仓直产补货"},
            ]},
        ],
    },
]

_KEY_ALIASES: dict[str, str] = {
    "demand_fence_days": "demand_time_fence_days",
    "planning_fence_days": "planning_time_fence_days",
    "consumption_window_days": "planning_time_fence_days",
    "horizon_days": "aps_horizon_days",
    "safety_stock_days": "default_safety_stock_days",
    "transit_lead_days": "default_transit_lead_days",
    "release_window_days": "wo_release_fence_days",
    "drp_transfer_priority": "prefer_drp_transfer",
    "same_family_setup_min": "standard_changeover_minutes",
    "grace_late_days": "schedule_grace_days",
}


_POLICY_ENSURED_DBS: set[str] = set()


def ensure_planning_policy_seeded(conn: sqlite3.Connection) -> None:
    from backend.app.db.cache import get_conn_db_key, is_readonly_conn

    db_key = get_conn_db_key(conn)
    if db_key in _POLICY_ENSURED_DBS:
        return
    if is_readonly_conn(conn):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS planning_policies (
            id INTEGER PRIMARY KEY,
            template_code TEXT NOT NULL DEFAULT 'fmcg_standard',
            policy_json TEXT NOT NULL DEFAULT '{}',
            updated_by TEXT NOT NULL DEFAULT '系统默认',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    row = conn.execute("SELECT id FROM planning_policies WHERE id = 1").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO planning_policies (id, template_code, policy_json, updated_by, updated_at) VALUES (1, ?, ?, ?, ?)",
            ("fmcg_standard", json.dumps(DEFAULT_POLICY, ensure_ascii=False), "系统默认", now_iso()),
        )
    _POLICY_ENSURED_DBS.add(db_key)


def _sync_downstream_tables(conn: sqlite3.Connection, policy: dict[str, Any], actor: str) -> None:
    """单一权威存储 planning_policies → 兼容投影表（只读投影，不允许界面单独改写）。"""
    ts = now_iso()

    def project_policy(policy_key: str, label: str, category: str, value: float, unit: str, min_n: float, max_n: float, desc: str) -> None:
        conn.execute(
            """
            INSERT INTO gov_policies (policy_key, label, category, value_num, unit, min_num, max_num, description, updated_by, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(policy_key) DO UPDATE SET
                label=excluded.label, category=excluded.category, value_num=excluded.value_num,
                unit=excluded.unit, min_num=excluded.min_num, max_num=excluded.max_num,
                description=excluded.description, updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (policy_key, label, category, float(value), unit, float(min_n), float(max_n), desc, actor, ts),
        )

    project_policy("aps_freeze_days", "APS 冻结期保护", "排程冻结", float(policy.get("freeze_days", 3)), "天", 0, 7, "未来 N 天为冻结期，禁止随意改排（与计划规则同源）")
    project_policy("safety_stock_deadband_pct", "安全库存防抖死区", "库存水位", float(policy.get("safety_stock_deadband_pct", 15.0)), "%", 5, 30, "库存相对安全线变动不足该比例不触发补产")
    project_policy("demand_lock_weekly", "周度预测锁版", "需求预测", 1.0 if policy.get("demand_lock_weekly", True) else 0.0, "开关", 0, 1, "周度锁版后周中只接受实单冲销与安全库存兜底")
    project_policy("dirty_data_sla_hours", "脏数据隔离处置时限", "数据治理", float(policy.get("dirty_data_sla_hours", 4.0)), "小时", 1, 48, "隔离区条目须在时限内修正或忽略")

    for flag_key, label, enabled, desc in (
        ("shadow_mode", "影子试运行模式", bool(policy.get("shadow_mode")), "开启后并行计算回测打分，不向 MES/车间正式下发"),
        ("recon_breaker", "账实差异熔断", bool(policy.get("recon_breaker_enabled", True)), "每日账实差异超过阈值自动熔断锁死下发"),
    ):
        conn.execute(
            """
            INSERT INTO gov_flags (flag_key, label, is_enabled, description, updated_by, updated_at)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(flag_key) DO UPDATE SET label=excluded.label, is_enabled=excluded.is_enabled,
                description=excluded.description, updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """,
            (flag_key, label, 1 if enabled else 0, desc, actor, ts),
        )

    constraint_map = [
        ("冻结期", float(policy.get("freeze_days", 3)), "硬约束", "天", "已由计划规则统一维护"),
        ("每日工时", float(policy.get("default_shift_hours", 8.0)), "硬约束", "h", "标准单班工时"),
        ("换线时间", float(policy.get("standard_changeover_minutes", 15.0)), "软约束", "分钟", "同品类换线时长，与换线矩阵同源"),
        ("交期权重", float(policy.get("line_weight_delivery", 0.45)), "权重", "—", "多线选线交期权重"),
        ("换线权重", float(policy.get("line_weight_changeover", 0.25)), "权重", "—", "多线选线换线权重"),
        ("成本权重", float(policy.get("line_weight_cost", 0.15)), "权重", "—", "多线选线成本权重"),
        ("加班工时上限", float(policy.get("overtime_hours_cap", 2.0)), "硬约束", "h/天", "每日加班上限"),
        ("允许周末加班", 1.0 if policy.get("allow_weekend_overtime") else 0.0, "软约束", "开关", "是否允许周末/休息日排产"),
        ("周末加班工时上限", float(policy.get("weekend_overtime_cap_hours", 4.0)), "硬约束", "小时/日", "非工作日单日加班上限"),
        ("加班综合费率", float(policy.get("overtime_cost_per_hour", 1240.0)), "成本参数", "元/小时", "加班小时综合成本"),
        ("外协单件成本", float(policy.get("subcontract_cost_per_case", 40.0)), "成本参数", "元/箱", "外协加工成本基准"),
        ("延交沟通折扣成本", float(policy.get("delay_cost_per_case", 7.5)), "成本参数", "元/箱", "延交补偿成本基准"),
        ("夜班日增工时", float(policy.get("extra_shift_hours_per_day", 4.0)), "成本参数", "小时/日", "增开夜班每日净增可用工时"),
        ("夜班周增成本", float(policy.get("extra_shift_weekly_cost", 8500.0)), "成本参数", "元/周", "增开夜班周度固定成本"),
    ]
    for item_name, val, itype, unit, note in constraint_map:
        from backend.app.db.repositories import aps_schedule_repo
        aps_schedule_repo.upsert_constraint_mirror(
            conn,
            item_name,
            item_type=itype,
            value_num=val,
            unit=unit,
            description=note,
            impact_note=f"统一规则镜像（{actor} 更新）",
        )

    for k, v in (
        ("demand:safety_stock_days", str(policy.get("default_safety_stock_days", 7.0))),
        ("demand:transit_lead_days", str(policy.get("default_transit_lead_days", 2))),
        ("policy:single_source", "planning_policies"),
    ):
        from backend.app.db.repositories import enterprise_config_repo
        enterprise_config_repo.set_kv(conn, k, v, updated_at=ts[:10])

    mfg_engineering_repo.update_changeover_duration(conn, "同品类换 SKU", float(policy.get("standard_changeover_minutes", 15.0)))
    mfg_engineering_repo.update_changeover_duration(conn, "过敏原 CIP 深洗", float(policy.get("allergen_cip_minutes", 45.0)))
    try:
        op_row = conn.execute("SELECT params_json FROM aps_orchestration_operators WHERE op_id = 'op_allergen_cip'").fetchone()
        if op_row:
            params = json.loads(str(op_row["params_json"] or "{}"))
            params["cip_duration_min"] = int(policy.get("allergen_cip_minutes", 45))
            platform_ops_repo.update_operator(conn, "op_allergen_cip", params_json=json.dumps(params, ensure_ascii=False))
    except Exception as _exc:
        _LOG.debug("ignored non-fatal error in services/planning_policy.py:436: %s", _exc)
    try:
        conn.execute("UPDATE sku_routings SET qc_hold_hours = ? WHERE stage_no = 1", (float(policy.get("qc_hold_hours_default", 1.5)),))
    except Exception as _exc:
        _LOG.debug("ignored non-fatal error in services/planning_policy.py:440: %s", _exc)
    try:
        ss_days_sync = max(0.0, float(policy.get("default_safety_stock_days") or 7.0))
        conn.execute("UPDATE warehouse_sku_stock SET safety_stock = ROUND(MAX(0.0, COALESCE(avg_wk_demand, 0.0)) / 7.0 * ?, 1) WHERE COALESCE(avg_wk_demand, 0.0) > 0", (ss_days_sync,))
        conn.execute("UPDATE finished_goods_inventory SET safety_stock = ROUND(MAX(0.0, COALESCE(avg_wk_demand, 0.0)) / 7.0 * ?, 1) WHERE COALESCE(avg_wk_demand, 0.0) > 0", (ss_days_sync,))
    except Exception as _exc:
        _LOG.debug("safety_stock sync skipped: %s", _exc)
    from backend.app.db.repositories.aps_schedule_repo import invalidate_active_schedule
    invalidate_active_schedule(conn, reason="planning_policy.py")
    bump_write_version(conn)


def get_shared_policy(conn: sqlite3.Connection) -> dict[str, Any]:
    """读取当前 L1/L2 分层统一计划策略（含版本感知缓存，消除高频循环内 500+ 次 DDL/SELECT）。"""
    from backend.app.db.cache import cached_read

    def _load() -> dict[str, Any]:
        ensure_planning_policy_seeded(conn)
        try:
            row = conn.execute("SELECT template_code, policy_json, updated_by, updated_at FROM planning_policies WHERE id = 1").fetchone()
        except Exception:
            row = None
        merged = dict(DEFAULT_POLICY)
        if row and row["policy_json"]:
            try:
                stored = json.loads(str(row["policy_json"]))
                if isinstance(stored, dict):
                    merged.update(stored)
            except Exception as _exc:
                _LOG.debug("ignored non-fatal error in services/planning_policy.py:463: %s", _exc)
        merged["demand_fence_days"] = merged["demand_time_fence_days"]
        merged["planning_fence_days"] = merged["planning_time_fence_days"]
        merged["consumption_window_days"] = merged["planning_time_fence_days"]
        merged["horizon_days"] = merged["aps_horizon_days"]
        merged["safety_stock_days"] = merged["default_safety_stock_days"]
        merged["transit_lead_days"] = merged["default_transit_lead_days"]
        merged["process_scrap_rate"] = round(float(merged["process_scrap_pct"]) / 100.0, 4)
        merged["release_window_days"] = merged["wo_release_fence_days"]
        merged["cip_allergen_hours"] = round(float(merged["allergen_cip_minutes"]) / 60.0, 2)
        merged["same_family_setup_min"] = merged["standard_changeover_minutes"]
        merged["drp_transfer_priority"] = bool(merged["prefer_drp_transfer"])

        templates_out = [
            {
                "code": t["template_code"],
                "name": t["template_name"],
                "template_code": t["template_code"],
                "template_name": t["template_name"],
                "description": t["description"],
                "highlights": t.get("highlights") or [],
            }
            for t in INDUSTRY_TEMPLATES.values()
        ]
        return {
            "active_template": str(row["template_code"]) if row else "fmcg_standard",
            "policy": merged,
            "updated_by": str(row["updated_by"]) if row else "系统默认",
            "updated_at": str(row["updated_at"]) if row else "",
            "groups": POLICY_GROUPS,
            "l0_workflow_groups": [],
            "l1_kernel_groups": POLICY_GROUPS[:3],
            "l2_fmcg_groups": POLICY_GROUPS[3:],
            "templates": templates_out,
        }

    return cached_read(conn, "planning_policy", (), _load, ttl_sec=300.0)


def _coerce_policy_patch_with_clamps(
    current: dict[str, Any],
    patch: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    clamped: list[dict[str, Any]] = []
    next_p = dict(current)
    # 先归一化别名键
    norm_patch: dict[str, Any] = {}
    for k, v in (patch or {}).items():
        if v is None:
            continue
        if k == "process_scrap_rate":
            fv = float(v)
            norm_patch["process_scrap_pct"] = round(fv * 100.0 if fv <= 0.5 else fv, 2)
        elif k == "cip_allergen_hours":
            norm_patch["allergen_cip_minutes"] = int(round(float(v) * 60.0))
        else:
            norm_patch[_KEY_ALIASES.get(k, k)] = v

    int_bounds = {
        "demand_time_fence_days": (1, 14),
        "planning_time_fence_days": (7, 42),
        "freeze_days": (0, 7),
        "aps_horizon_days": (7, 30),
        "default_transit_lead_days": (0, 14),
        "lot_multiple_cases": (1, 1000),
        "moq_cases": (10, 5000),
        "wo_release_fence_days": (1, 14),
        "schedule_grace_days": (0, 5),
        "allergen_cip_minutes": (10, 240),
        "standard_changeover_minutes": (5, 120),
        "channel_shelf_life_ka_pct": (30, 90),
        "channel_shelf_life_ecom_pct": (20, 80),
        "channel_shelf_life_clearance_pct": (10, 70),
        "order_consume_window_days": (1, 28),
        "cold_start_min_weeks": (4, 26),
        "peak_prebuild_weeks": (0, 16),
        "branch_archive_days": (7, 365),
        "ss_shelf_buffer_days": (0, 30),
        "ss_error_lookback_weeks": (4, 52),
        "ss_manual_default_ttl_days": (1, 365),
        "in_transit_buffer_days_ambient": (0, 10),
        "in_transit_buffer_days_cold": (0, 14),
        "in_transit_buffer_days_qms": (0, 14),
        "near_expiry_warn_days": (7, 180),
        "near_expiry_critical_days": (1, 90),
        "aps_shelf_life_soft_penalty": (100, 50000),
        "work_days_per_week": (5, 7),
        "factor_backtest_window_weeks": (4, 26),
        "min_split_qty_cases": (20, 2000),
    }
    float_bounds = {
        "default_safety_stock_days": (0.0, 60.0),
        "safety_stock_deadband_pct": (5.0, 30.0),
        "process_scrap_pct": (0.0, 20.0),
        "default_shift_hours": (4.0, 20.0),
        "overtime_cost_per_hour": (200.0, 5000.0),
        "qc_hold_hours_default": (0.0, 12.0),
        "line_weight_delivery": (0.0, 1.0),
        "line_weight_changeover": (0.0, 1.0),
        "line_weight_cost": (0.0, 1.0),
        "line_weight_balance": (0.0, 1.0),
        "promo_cannibalization_pct": (0.0, 80.0),
        "safety_stock_service_level_pct": (50.0, 99.9),
        "safety_stock_lead_time_cv_pct": (0.0, 100.0),
        "peak_prebuild_uplift_pct": (0.0, 100.0),
        "fg_qa_hold_hours": (0.0, 72.0),
        "raw_qa_hold_hours": (0.0, 72.0),
        "recon_breaker_threshold_pct": (0.1, 5.0),
        "dirty_data_sla_hours": (1.0, 48.0),
        "overtime_hours_cap": (0.0, 8.0),
        "weekend_overtime_cap_hours": (0.0, 12.0),
        "subcontract_cost_per_case": (0.0, 500.0),
        "delay_cost_per_case": (0.0, 200.0),
        "extra_shift_hours_per_day": (1.0, 12.0),
        "extra_shift_weekly_cost": (0.0, 50000.0),
        "changeover_downtime_cost_per_hour": (0.0, 5000.0),
        "branch_forecast_deadband_pct": (0.0, 20.0),
        "branch_ss_deadband_cases": (0.0, 500.0),
        "reverse_gap_min_trigger_cases": (0.0, 5000.0),
        "ss_sl_a_pct": (50.0, 99.9),
        "ss_sl_b_pct": (50.0, 99.9),
        "ss_sl_c_pct": (50.0, 99.9),
        "ss_recompute_deadband_pct": (0.0, 50.0),
        "daily_overtime_cap_hours": (0.0, 6.0),
        "weather_temp_delta_trigger_c": (1.0, 10.0),
        "factor_backtest_min_wape_gain_pct": (0.0, 10.0),
        "changeover_light_min": (0.0, 120.0),
        "cip_deep_clean_min": (0.0, 240.0),
        "ddmrp_red_zone_ratio": (0.25, 0.85),
        "ddmrp_green_cycle_days": (1.0, 21.0),
    }
    bool_keys = {
        "prefer_drp_transfer",
        "enable_alternate_substitution",
        "eta_driven_earliest_start",
        "urgent_order_priority_reservation",
        "allow_implicit_baseline_overtime",
        "fefo_enabled",
        "multi_stage_enabled",
        "parallel_stations_enabled",
        "sandbox_auto_navigate_aps",
        "enable_ss_borrow_pool",
        "enable_shelf_life_control",
        "allow_freeze_gap_insert",
        "cold_start_enabled",
        "dynamic_safety_stock_enabled",
        "shadow_mode",
        "recon_breaker_enabled",
        "demand_lock_weekly",
        "allow_weekend_overtime",
        "role_mask_financial_for_scheduler",
        "ai_allow_draft_branch",
        "enable_dynamic_lot_split",
        "enable_green_buffer_absorption",
        "enable_cross_line_campaign",
    }

    for k, v in norm_patch.items():
        if k in int_bounds:
            lo, hi = int_bounds[k]
            req = float(v)
            app = max(lo, min(hi, int(round(req))))
            if req < lo or req > hi:
                clamped.append({"key": k, "requested": req, "applied": app, "min": lo, "max": hi, "message": f"{k} 超出允许范围 [{lo}, {hi}]，已从 {req:g} 修正为 {app}"})
            next_p[k] = app
        elif k in float_bounds:
            lo, hi = float_bounds[k]
            req = float(v)
            app = round(max(lo, min(hi, req)), 2)
            if req < lo or req > hi:
                clamped.append({"key": k, "requested": req, "applied": app, "min": lo, "max": hi, "message": f"{k} 超出允许范围 [{lo}, {hi}]，已从 {req:g} 修正为 {app}"})
            next_p[k] = app
        elif k == "shelf_life_acceptance_ratio":
            val = float(v)
            if val > 1.0:
                val = val / 100.0
            next_p[k] = round(max(0.1, min(0.8, val)), 3)
        elif k in bool_keys:
            next_p[k] = bool(v)
        elif k == "consumption_mode" and str(v) in ("max_consume", "order_only_dtf"):
            next_p[k] = str(v)
        elif k == "lot_sizing_rule" and str(v) in ("L4L", "FOQ", "POQ"):
            next_p[k] = str(v)
        elif k == "line_selection_strategy" and str(v) in ("fastest_delivery", "lowest_changeover", "lowest_cost", "load_balance"):
            next_p[k] = str(v)
            presets = {
                "fastest_delivery": (0.50, 0.20, 0.15, 0.15),
                "lowest_changeover": (0.20, 0.55, 0.15, 0.10),
                "lowest_cost": (0.20, 0.20, 0.45, 0.15),
                "load_balance": (0.25, 0.15, 0.15, 0.45),
            }
            wd, wc, wcost, wb = presets[str(v)]
            next_p["line_weight_delivery"] = wd
            next_p["line_weight_changeover"] = wc
            next_p["line_weight_cost"] = wcost
            next_p["line_weight_balance"] = wb
        elif k == "aps_edit_mode" and str(v) in ("strict_sandbox", "protected_with_override", "direct_edit"):
            next_p[k] = str(v)
        elif k == "freeze_mode" and str(v) in ("fixed_days", "order_status", "hybrid"):
            next_p[k] = str(v)
        elif k == "default_regenerate_mode" and str(v) in ("keep_locked", "clear_manual", "sync_demand_full"):
            next_p[k] = str(v)
        elif k == "warehouse_mode" and str(v) in ("auto", "multi_drp", "single"):
            next_p[k] = str(v)
        elif k == "changeover_mode" and str(v) in ("allergen_cip", "color_scent_clean", "mold_tooling", "none"):
            next_p[k] = str(v)
        elif k == "primary_unit" and str(v).strip() in ("箱", "件", "托", "套", "瓶", "kg"):
            next_p[k] = str(v).strip()
        elif k == "hold_stage_label" and str(v).strip():
            next_p[k] = str(v).strip()[:24]
        elif k == "cold_start_analog_source":
            val_s = str(v).strip()
            next_p[k] = val_s[:64] if val_s else "same_category"
        elif k in ("template_code", "template_name"):
            next_p[k] = str(v)
        elif k in ("shift_start_hhmm", "shift_end_hhmm"):
            sv = str(v).strip()
            if len(sv) == 5 and ":" in sv:
                next_p[k] = sv
        elif k in ("freeze_unlock_roles", "reverse_cap_options_order"):
            next_p[k] = str(v).strip()[:120]
        elif k == "default_display_unit" and str(v).strip() in ("万箱", "箱", "万元", "吨", "件"):
            next_p[k] = str(v).strip()

    if next_p["planning_time_fence_days"] < next_p["demand_time_fence_days"]:
        req_ptf = next_p["planning_time_fence_days"]
        next_p["planning_time_fence_days"] = next_p["demand_time_fence_days"] + 7
        clamped.append({"key": "planning_time_fence_days", "requested": req_ptf, "applied": next_p["planning_time_fence_days"], "min": next_p["demand_time_fence_days"], "max": 42, "message": f"计划时界须不小于需求时界，已调整为 {next_p['planning_time_fence_days']} 天"})
    return next_p, clamped


def _coerce_policy_patch(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    res, _ = _coerce_policy_patch_with_clamps(current, patch)
    return res


def update_shared_policy(
    conn: sqlite3.Connection,
    *,
    patch: dict[str, Any],
    actor: str = "企业管理员",
) -> dict[str, Any]:
    """保存统一共享计划策略，写入审计日志并全链路即时联动。"""
    cur_wrap = get_shared_policy(conn)
    before = cur_wrap["policy"]
    updated, clamped_fields = _coerce_policy_patch_with_clamps(before, patch)
    canonical_keys = list(DEFAULT_POLICY.keys())
    changed_keys = [k for k in canonical_keys if before.get(k) != updated.get(k)]
    if changed_keys and "template_code" not in patch:
        updated["template_code"] = "custom"
        updated["template_name"] = "企业自定义策略"

    ts = now_iso()
    store_obj = {k: updated[k] for k in canonical_keys if k in updated}
    conn.execute(
        "UPDATE planning_policies SET template_code = ?, policy_json = ?, updated_by = ?, updated_at = ? WHERE id = 1",
        (str(updated.get("template_code") or "custom"), json.dumps(store_obj, ensure_ascii=False), actor, ts),
    )
    ss_before = 0.0
    affected_skus = 0
    manual_overrides = 0
    try:
        ss_before = float(conn.execute("SELECT COALESCE(SUM(safety_stock), 0.0) FROM warehouse_sku_stock").fetchone()[0] or 0.0)
        affected_skus = int(conn.execute("SELECT COUNT(*) FROM warehouse_sku_stock WHERE COALESCE(avg_wk_demand, 0.0) > 0").fetchone()[0] or 0)
    except Exception as _exc:
        _LOG.debug("ss_before read skipped: %s", _exc)
    try:
        manual_overrides = int(conn.execute("SELECT COUNT(*) FROM safety_stock_schedules").fetchone()[0] or 0)
    except Exception as _exc:
        _LOG.debug("manual_overrides read skipped: %s", _exc)
    _sync_downstream_tables(conn, updated, actor)
    ss_after = 0.0
    try:
        ss_after = float(conn.execute("SELECT COALESCE(SUM(safety_stock), 0.0) FROM warehouse_sku_stock").fetchone()[0] or 0.0)
    except Exception as _exc:
        _LOG.debug("ss_after read skipped: %s", _exc)
    if changed_keys:
        diff_txt = "；".join(f"{k}: {before.get(k)} → {updated.get(k)}" for k in changed_keys[:6])
        append_audit(
            conn,
            actor=actor,
            action_type="更新计划与排程规则",
            target_obj="planning_policies",
            before_val=str(before.get("template_name") or ""),
            after_val=diff_txt,
            approval_status="已生效",
            notes="预测、库存、净需求、工单投放与 APS 排程规则即时联动生效",
        )
    res_wrap = get_shared_policy(conn)
    res_wrap["clamped_fields"] = clamped_fields
    res_wrap["impact_receipt"] = {
        "changed_keys": changed_keys,
        "clamped_fields": clamped_fields,
        "default_safety_stock_days_before": float(before.get("default_safety_stock_days", 7.0)),
        "default_safety_stock_days_after": float(updated.get("default_safety_stock_days", 7.0)),
        "affected_skus_count": affected_skus,
        "manual_override_count": manual_overrides,
        "safety_stock_before_cases": round(ss_before, 1),
        "safety_stock_after_cases": round(ss_after, 1),
        "safety_stock_delta_cases": round(ss_after - ss_before, 1),
    }
    return res_wrap


def apply_industry_template(
    conn: sqlite3.Connection,
    *,
    template_code: str,
    actor: str = "企业管理员",
) -> dict[str, Any]:
    tpl = INDUSTRY_TEMPLATES.get(template_code.strip())
    if tpl is None:
        raise ValueError(f"未找到行业策略模板：{template_code}")
    return update_shared_policy(conn, patch=dict(tpl["values"]), actor=actor)


def adjust_finished_goods_on_hand(conn: Any, sku_id: str, delta_qty: float) -> None:
    """单写者成品库存账调整（正数增加，负数扣减且下限为 0）。"""
    if delta_qty < 0:
        conn.execute(
            "UPDATE finished_goods_inventory SET on_hand = MAX(0, on_hand - ?) WHERE sku_id = ?",
            (abs(float(delta_qty)), sku_id),
        )
    elif delta_qty > 0:
        conn.execute(
            "UPDATE finished_goods_inventory SET on_hand = on_hand + ? WHERE sku_id = ?",
            (float(delta_qty), sku_id),
        )
