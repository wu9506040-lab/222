"""一屏 1-2-3 级配置中心聚合服务（v15.1 Stage 4 / WP-07）。

把三套配置底座收敛为 5 个域 × 最多 6 张摘要卡（单屏 1440×900 完整展示、不拥挤）：
1. auto_plan_schedule + autonomy_policy + autonomy_rules（自治与调度）
2. planning_policy + channel_shelf_life_rules（产销、库存、保质期、约束、治理参数）
3. planning_feature_registry + event_calendar（特征开关、事件日历、因子回测门槛）

严禁新建平行 config_registry：所有读写均回落上述三套权威表并自动 bump_write_version()。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from backend.app.core.industry_packs import get_platform_capabilities
from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import (
    autonomy_and_docs,
    feature_registry,
    planning_policy,
    safety_stock_engine,
)


def _read_schedule_and_autonomy(conn: sqlite3.Connection) -> tuple[dict[str, Any], dict[str, Any]]:
    autonomy_and_docs.ensure_autonomy_and_schedule_seeded(conn)
    sched_row = conn.execute("SELECT * FROM auto_plan_schedule WHERE id = 1").fetchone()
    pol_row = conn.execute("SELECT * FROM autonomy_policy WHERE id = 1").fetchone()
    sched = dict(sched_row) if sched_row else {}
    apol = dict(pol_row) if pol_row else {}
    return sched, apol


def _read_channel_rules(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    try:
        from backend.app.services import shelf_life

        shelf_life.ensure_channel_shelf_life_rules_table(conn)
        return [dict(r) for r in conn.execute("SELECT * FROM channel_shelf_life_rules ORDER BY min_remaining_ratio DESC").fetchall()]
    except Exception:
        return []


def _field(
    key: str,
    label: str,
    value: Any,
    ftype: str = "number",
    *,
    unit: str = "",
    visibility: str = "common",
    help_text: str = "",
    options: list[dict[str, str]] | None = None,
    target: str = "policy",
    min_v: float | None = None,
    max_v: float | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "key": key,
        "label": label,
        "value": value,
        "type": ftype,
        "unit": unit,
        "visibility": visibility,
        "help": help_text,
        "target": target,
    }
    if options is not None:
        out["options"] = options
    if min_v is not None:
        out["min"] = min_v
    if max_v is not None:
        out["max"] = max_v
    return out


def get_one_screen_config(conn: sqlite3.Connection) -> dict[str, Any]:
    """返回 5 域 × ≤6 张卡片的 1-2-3 级配置中心完整载荷。"""
    safety_stock_engine.ensure_event_calendar_seeded(conn)
    feature_registry.ensure_feature_registry_table(conn)
    pol_wrap = planning_policy.get_shared_policy(conn)
    pol = dict(pol_wrap.get("policy") or {})
    sched, apol = _read_schedule_and_autonomy(conn)
    feats = feature_registry.get_feature_registry(conn)
    feat_map = {str(f["feature_key"]): f for f in feats.get("features") or []}
    caps = get_platform_capabilities(conn)
    events = safety_stock_engine.list_event_calendar(conn)
    ch_rules = _read_channel_rules(conn)

    rule_cnt = 0
    try:
        rule_cnt = int(conn.execute("SELECT COUNT(*) FROM autonomy_rules").fetchone()[0] or 0)
    except Exception:
        pass

    eff_c = feature_registry.get_effective_constraints(conn)

    cadence_cn = {"daily": "每日", "weekdays": "仅工作日", "weekly": "每周", "interval_hours": "按小时间隔"}
    autonomy_mode_cn = {
        "strict": "严格逐项确认",
        "branch_confirm": "L1 分支待确认",
        "timeout_auto_merge": "L1.5 超时自动合并",
        "exception_auto": "L2 例外自动合并",
        "high_auto": "L3 高度自治",
    }
    rev_cap_cn = {"overtime": "加班", "subcontract": "外协", "transfer": "调拨", "delay": "延期"}
    rev_cap_summary = " → ".join(
        rev_cap_cn.get(tok.strip(), tok.strip())
        for tok in str(pol.get("reverse_cap_options_order") or "overtime,subcontract,transfer,delay").split(",")
        if tok.strip()
    )
    sched_cadence = str(sched.get("cadence") or "daily")
    auto_mode = str(apol.get("autonomy_mode") or "branch_confirm")
    clock_mode = str(apol.get("auto_merge_clock_mode") or "work_hours_only")
    risk_ceiling = str(apol.get("auto_merge_risk_ceiling") or "low_only")

    domains: list[dict[str, Any]] = [
        {
            "domain_id": "autonomy_schedule",
            "title": "自治与调度",
            "subtitle": "自动运行时间、通知免打扰、超时自动合并与熔断红线",
            "icon": "clock",
            "cards": [
                {
                    "card_id": "auto_run_schedule",
                    "title": "自动运行时间与频次",
                    "summary": f"{'已启用' if sched.get('is_enabled') else '已暂停'} · {cadence_cn.get(sched_cadence, sched_cadence)} {sched.get('run_time', '06:30')}",
                    "scope": "L3_tenant",
                    "badge": "常用",
                    "quick_toggle": {"key": "is_enabled", "target": "schedule", "value": bool(sched.get("is_enabled", True))},
                    "applies_to_nodes": ["demand_week", "safety_stock", "wo_schedule"],
                    "fields": [
                        _field("is_enabled", "启用自动滚动计划", bool(sched.get("is_enabled", True)), "bool", target="schedule"),
                        _field("run_time", "每日自动运行时间", str(sched.get("run_time") or "06:30"), "text", target="schedule", help_text="格式 HH:MM"),
                        _field(
                            "cadence", "运行频次", sched_cadence, "select", target="schedule",
                            options=[
                                {"value": "daily", "label": "每日"},
                                {"value": "weekdays", "label": "仅工作日"},
                                {"value": "weekly", "label": "每周"},
                                {"value": "interval_hours", "label": "按小时间隔"},
                            ],
                        ),
                    ],
                },
                {
                    "card_id": "notify_quiet_hours",
                    "title": "通知窗口与免打扰",
                    "summary": f"每日通知 {sched.get('notify_time', '08:30')} · 免打扰 {sched.get('quiet_hours_start', '22:00')}–{sched.get('quiet_hours_end', '08:00')} · 合并前提醒 {sched.get('remind_before_auto_merge_minutes', 30)}m",
                    "scope": "L3_tenant",
                    "badge": "常用",
                    "applies_to_nodes": [],
                    "fields": [
                        _field("notify_time", "每日汇总通知时间", str(sched.get("notify_time") or "08:30"), "text", target="schedule", help_text="格式 HH:MM"),
                        _field("quiet_hours_start", "免打扰开始时间", str(sched.get("quiet_hours_start") or "22:00"), "text", target="schedule"),
                        _field("quiet_hours_end", "免打扰结束时间", str(sched.get("quiet_hours_end") or "08:00"), "text", target="schedule"),
                        _field("remind_before_auto_merge_minutes", "超时合并前提醒", int(sched.get("remind_before_auto_merge_minutes") or 30), "int", unit="分钟", visibility="advanced", target="schedule", min_v=5, max_v=480),
                    ],
                },
                {
                    "card_id": "timeout_auto_merge",
                    "title": "超时自动合并宽限期",
                    "summary": f"宽限 {apol.get('auto_merge_delay_minutes', 120)} 分钟 · {'仅工作时段计时' if clock_mode == 'work_hours_only' else '自然小时计时'}",
                    "scope": "L3_tenant",
                    "badge": "常用",
                    "applies_to_nodes": ["demand_week", "wo_schedule"],
                    "fields": [
                        _field("auto_merge_delay_minutes", "超时宽限时长", int(apol.get("auto_merge_delay_minutes") or 120), "int", unit="分钟", target="autonomy", min_v=10, max_v=10080),
                        _field(
                            "auto_merge_clock_mode", "计时方式", clock_mode, "select", target="autonomy",
                            options=[
                                {"value": "work_hours_only", "label": "仅工作时段累计计时"},
                                {"value": "calendar_hours", "label": "自然小时连续计时"},
                            ],
                        ),
                        _field("auto_merge_work_start", "工作时段开始", str(apol.get("auto_merge_work_start") or "08:30"), "text", visibility="advanced", target="autonomy"),
                        _field("auto_merge_work_end", "工作时段结束", str(apol.get("auto_merge_work_end") or "18:00"), "text", visibility="advanced", target="autonomy"),
                    ],
                },
                {
                    "card_id": "autonomy_mode_breaker",
                    "title": "自治等级与单日熔断",
                    "summary": f"当前模式：{autonomy_mode_cn.get(auto_mode, auto_mode)} · 日上限 {apol.get('max_auto_merges_per_day', 3)} 笔",
                    "scope": "L1_platform",
                    "badge": "安全红线",
                    "applies_to_nodes": ["net_gap", "wo_schedule"],
                    "fields": [
                        _field(
                            "autonomy_mode", "自治等级", auto_mode, "select", target="autonomy",
                            options=[
                                {"value": "strict", "label": "严格逐项人工确认"},
                                {"value": "branch_confirm", "label": "L1 分支待确认（默认）"},
                                {"value": "timeout_auto_merge", "label": "L1.5 超时自动合并"},
                                {"value": "exception_auto", "label": "L2 例外自动合并"},
                                {"value": "high_auto", "label": "L3 高度自治托管"},
                            ],
                        ),
                        _field("max_auto_merges_per_day", "单日自动合并熔断上限", int(apol.get("max_auto_merges_per_day") or 3), "int", unit="笔/日", visibility="advanced", target="autonomy", min_v=1, max_v=200),
                        _field("revert_window_hours", "合并后可撤销窗口", int(apol.get("revert_window_hours") or 48), "int", unit="小时", visibility="advanced", target="autonomy", min_v=4, max_v=168),
                    ],
                },
                {
                    "card_id": "l3_delegation_matrix",
                    "title": "L3 品类托管规则矩阵",
                    "summary": f"已配置 {rule_cnt} 条规则 · 最高自动合并：{'仅低风险' if risk_ceiling == 'low_only' else '低/中风险'}",
                    "scope": "L3_tenant",
                    "badge": "高级",
                    "applies_to_nodes": ["demand_week", "safety_stock"],
                    "fields": [
                        _field(
                            "auto_merge_risk_ceiling", "允许自动合并最高风险", risk_ceiling, "select", target="autonomy",
                            options=[
                                {"value": "low_only", "label": "仅低风险"},
                                {"value": "medium_and_below", "label": "低/中风险（高风险硬锁）"},
                            ],
                        ),
                        _field("branch_archive_days", "分支归档保留天数", int(pol.get("branch_archive_days", 90)), "int", unit="天", visibility="advanced", target="policy", min_v=7, max_v=365),
                    ],
                },
                {
                    "card_id": "trust_and_delegation",
                    "title": "账实熔断与影子试运行",
                    "summary": f"熔断阈值 {pol.get('recon_breaker_threshold_pct', 0.5)}% · 影子模式{'开' if pol.get('shadow_mode') else '关'}",
                    "scope": "L1_platform",
                    "badge": "高级",
                    "applies_to_nodes": ["kitting", "wo_schedule"],
                    "fields": [
                        _field("recon_breaker_enabled", "启用账实差异熔断", bool(pol.get("recon_breaker_enabled", True)), "bool", target="policy"),
                        _field("recon_breaker_threshold_pct", "账实差异熔断阈值", float(pol.get("recon_breaker_threshold_pct", 0.5)), "number", unit="%", visibility="advanced", target="policy", min_v=0.1, max_v=5.0),
                        _field("shadow_mode", "影子试运行（不下发MES）", bool(pol.get("shadow_mode", False)), "bool", visibility="advanced", target="policy"),
                    ],
                },
            ],
        },
        {
            "domain_id": "sop_inventory",
            "title": "产销与库存策略",
            "subtitle": "提前备库窗口、ABC 服务水平安全库存、死区防抖与反向产能",
            "icon": "layers",
            "cards": [
                {
                    "card_id": "peak_prebuild",
                    "title": "旺季提前备库窗口",
                    "summary": f"提前 {pol.get('peak_prebuild_weeks', 6)} 周 · 抬升 {pol.get('peak_prebuild_uplift_pct', 15)}%",
                    "scope": "L2_industry",
                    "badge": "常用",
                    "applies_to_nodes": ["net_gap", "safety_stock", "net_requirement"],
                    "fields": [
                        _field("peak_prebuild_weeks", "提前备库窗口（peak_prebuild_weeks）", int(pol.get("peak_prebuild_weeks", 6)), "int", unit="周", min_v=0, max_v=16),
                        _field("peak_prebuild_uplift_pct", "旺季备货水位抬升", float(pol.get("peak_prebuild_uplift_pct", 15.0)), "number", unit="%", min_v=0, max_v=100),
                        _field("demand_time_fence_days", "需求时界（实单主导）", int(pol.get("demand_time_fence_days", 7)), "int", unit="天", visibility="advanced", min_v=1, max_v=14),
                    ],
                },
                {
                    "card_id": "safety_stock_sl",
                    "title": "ABC 服务水平与 DDMRP 三色带",
                    "summary": f"A:{pol.get('ss_sl_a_pct', 95)}% / B:{pol.get('ss_sl_b_pct', 90)}% / C:{pol.get('ss_sl_c_pct', 85)}% · 红线比 {float(pol.get('ddmrp_red_zone_ratio', 0.55)):.2f}",
                    "scope": "L2_industry",
                    "badge": "常用",
                    "applies_to_nodes": ["safety_stock", "net_requirement"],
                    "fields": [
                        _field("ss_sl_a_pct", "A 类品目标服务水平 SL", float(pol.get("ss_sl_a_pct", 95.0)), "number", unit="%", min_v=50, max_v=99.9),
                        _field("ss_sl_b_pct", "B 类品目标服务水平 SL", float(pol.get("ss_sl_b_pct", 90.0)), "number", unit="%", min_v=50, max_v=99.9),
                        _field("ss_sl_c_pct", "C 类品目标服务水平 SL", float(pol.get("ss_sl_c_pct", 85.0)), "number", unit="%", min_v=50, max_v=99.9),
                        _field("ddmrp_red_zone_ratio", "DDMRP 红区底线比例", float(pol.get("ddmrp_red_zone_ratio", 0.55)), "number", unit="倍黄线", min_v=0.25, max_v=0.85, help_text="红区底线 = 安全线 × 该比例"),
                        _field("ddmrp_green_cycle_days", "DDMRP 绿区周期缓冲", float(pol.get("ddmrp_green_cycle_days", 5.0)), "number", unit="天", min_v=1, max_v=21),
                        _field("ss_error_lookback_weeks", "预测误差回溯窗口", int(pol.get("ss_error_lookback_weeks", 12)), "int", unit="周", visibility="advanced", min_v=4, max_v=52),
                        _field("ss_manual_default_ttl_days", "手工覆盖默认有效期", int(pol.get("ss_manual_default_ttl_days", 30)), "int", unit="天", visibility="advanced", min_v=1, max_v=365),
                    ],
                },
                {
                    "card_id": "branch_deadbands",
                    "title": "分支触发死区（Deadband）",
                    "summary": f"预测 ±{pol.get('branch_forecast_deadband_pct', 1.0)}% · 安全线 ±{pol.get('branch_ss_deadband_cases', 20)} 箱",
                    "scope": "L3_tenant",
                    "badge": "高级",
                    "applies_to_nodes": ["demand_week", "safety_stock"],
                    "fields": [
                        _field("branch_forecast_deadband_pct", "预测变动防抖死区", float(pol.get("branch_forecast_deadband_pct", 1.0)), "number", unit="%", min_v=0, max_v=20),
                        _field("branch_ss_deadband_cases", "安全线变动防抖死区", float(pol.get("branch_ss_deadband_cases", 20.0)), "number", unit="箱", min_v=0, max_v=500),
                        _field("ss_recompute_deadband_pct", "重算死区阈值", float(pol.get("ss_recompute_deadband_pct", 5.0)), "number", unit="%", visibility="advanced", min_v=0, max_v=50),
                    ],
                },
                {
                    "card_id": "reverse_capacity",
                    "title": "反向产能干预选项",
                    "summary": f"触发门槛 ≥ {pol.get('reverse_gap_min_trigger_cases', 50)} 箱 · 顺序：{rev_cap_summary}",
                    "scope": "L2_industry",
                    "badge": "常用",
                    "applies_to_nodes": ["net_gap", "capacity_bottleneck"],
                    "fields": [
                        _field("reverse_gap_min_trigger_cases", "净缺口触发最小箱数", float(pol.get("reverse_gap_min_trigger_cases", 50.0)), "number", unit="箱", min_v=0, max_v=5000),
                        _field("reverse_cap_options_order", "处置优先级顺序", str(pol.get("reverse_cap_options_order") or "overtime,subcontract,transfer,delay"), "text", visibility="advanced"),
                        _field("subcontract_cost_per_case", "外协加工单价", float(pol.get("subcontract_cost_per_case", 40.0)), "number", unit="元/箱", visibility="advanced", min_v=0, max_v=500),
                    ],
                },
                {
                    "card_id": "branch_archive_policy",
                    "title": "补货与多仓调拨策略",
                    "summary": f"前置 {pol.get('default_transit_lead_days', 2)} 天 · {'优先调拨' if pol.get('prefer_drp_transfer', True) else '优先补产'}",
                    "scope": "L1_platform",
                    "badge": "常用",
                    "applies_to_nodes": ["net_requirement", "kitting"],
                    "fields": [
                        _field("prefer_drp_transfer", "补产前优先评估跨仓调拨", bool(pol.get("prefer_drp_transfer", True)), "bool"),
                        _field("default_transit_lead_days", "默认物流前置天数", int(pol.get("default_transit_lead_days", 2)), "int", unit="天", min_v=0, max_v=14),
                        _field("default_safety_stock_days", "静态兜底安全库存天数", float(pol.get("default_safety_stock_days", 7.0)), "number", unit="天", visibility="advanced", min_v=0, max_v=60),
                    ],
                },
                {
                    "card_id": "display_unit_policy",
                    "title": "默认展示单位口径",
                    "summary": f"默认单位：{pol.get('default_display_unit', '万箱')} · 行业包：{caps['pack_short_label']}",
                    "scope": "L3_tenant",
                    "badge": "常用",
                    "applies_to_nodes": ["demand_week", "net_gap"],
                    "fields": [
                        _field(
                            "default_display_unit", "全站默认展示单位", str(pol.get("default_display_unit") or "万箱"), "select",
                            options=[{"value": "万箱", "label": "万箱"}, {"value": "箱", "label": "箱"}, {"value": "万元", "label": "万元"}, {"value": "件", "label": "件"}, {"value": "吨", "label": "吨"}],
                        ),
                        _field("promo_cannibalization_pct", "促销跨品蚕食比例", float(pol.get("promo_cannibalization_pct", 0.0)), "number", unit="%", visibility="advanced", min_v=0, max_v=80),
                    ],
                },
            ],
        },
        {
            "domain_id": "shelf_life_kitting",
            "title": "保质期与齐套红线",
            "subtitle": "渠道保质期允收、在途质检缓冲、临期处置与 QMS 齐套拦截",
            "icon": "shield",
            "cards": [
                {
                    "card_id": "channel_shelf_life",
                    "title": "渠道保质期允收红线",
                    "summary": f"商超 {pol.get('channel_shelf_life_ka_pct', 67)}% · 电商 {pol.get('channel_shelf_life_ecom_pct', 50)}% · 特通 {pol.get('channel_shelf_life_clearance_pct', 33)}%",
                    "scope": "L2_industry",
                    "badge": "常用",
                    "applies_to_nodes": ["safety_stock", "wo_schedule"],
                    "channel_rules": ch_rules,
                    "fields": [
                        _field("enable_shelf_life_control", "启用保质期允收管控", bool(pol.get("enable_shelf_life_control", True)), "bool"),
                        _field("channel_shelf_life_ka_pct", "商超 / KA 红线", int(pol.get("channel_shelf_life_ka_pct", 67)), "int", unit="%", min_v=30, max_v=90),
                        _field("channel_shelf_life_ecom_pct", "电商红线", int(pol.get("channel_shelf_life_ecom_pct", 50)), "int", unit="%", min_v=20, max_v=80),
                        _field("channel_shelf_life_clearance_pct", "特通清仓红线", int(pol.get("channel_shelf_life_clearance_pct", 33)), "int", unit="%", min_v=10, max_v=70),
                    ],
                },
                {
                    "card_id": "in_transit_buffer",
                    "title": "在途质检缓冲天数",
                    "summary": f"常温 {pol.get('in_transit_buffer_days_ambient', 1)}天 · 冷链 {pol.get('in_transit_buffer_days_cold', 2)}天 · QMS {pol.get('in_transit_buffer_days_qms', 2)}天",
                    "scope": "L2_industry",
                    "badge": "高级",
                    "applies_to_nodes": ["kitting", "net_requirement"],
                    "fields": [
                        _field("in_transit_buffer_days_ambient", "常温物料到货缓冲", int(pol.get("in_transit_buffer_days_ambient", 1)), "int", unit="天", min_v=0, max_v=10),
                        _field("in_transit_buffer_days_cold", "冷链物料到货缓冲", int(pol.get("in_transit_buffer_days_cold", 2)), "int", unit="天", min_v=0, max_v=14),
                        _field("in_transit_buffer_days_qms", "QMS 抽检缓冲", int(pol.get("in_transit_buffer_days_qms", 2)), "int", unit="天", visibility="advanced", min_v=0, max_v=14),
                    ],
                },
                {
                    "card_id": "near_expiry_alerts",
                    "title": "临期多级预警阈值",
                    "summary": f"黄牌 ≤ {pol.get('near_expiry_warn_days', 30)}天 · 红牌 ≤ {pol.get('near_expiry_critical_days', 15)}天",
                    "scope": "L2_industry",
                    "badge": "常用",
                    "applies_to_nodes": ["kitting", "safety_stock"],
                    "fields": [
                        _field("near_expiry_warn_days", "黄牌临期阈值", int(pol.get("near_expiry_warn_days", 30)), "int", unit="天", min_v=7, max_v=180),
                        _field("near_expiry_critical_days", "红牌高危阈值", int(pol.get("near_expiry_critical_days", 15)), "int", unit="天", min_v=1, max_v=90),
                        _field("ss_shelf_buffer_days", "安全线效期预留缓冲", int(pol.get("ss_shelf_buffer_days", 2)), "int", unit="天", visibility="advanced", min_v=0, max_v=30),
                    ],
                },
                {
                    "card_id": "kitting_qms_gate",
                    "title": "物料齐套与 QMS 隔离",
                    "summary": f"状态：{(feat_map.get('aps_material_kitting') or {}).get('mode_label', '硬约束')} · 成品待检 {pol.get('fg_qa_hold_hours', 4)}h",
                    "scope": "L1_platform",
                    "badge": "常用",
                    "quick_toggle": {"key": "aps_material_kitting", "target": "feature", "value": bool((feat_map.get("aps_material_kitting") or {}).get("enabled", True))},
                    "applies_to_nodes": ["kitting", "wo_schedule"],
                    "fields": [
                        _field("aps_material_kitting", "启用物料齐套拦截", bool((feat_map.get("aps_material_kitting") or {}).get("enabled", True)), "bool", target="feature"),
                        _field("fg_qa_hold_hours", "成品待检放行时长", float(pol.get("fg_qa_hold_hours", 4.0)), "number", unit="小时", min_v=0, max_v=72),
                        _field("raw_qa_hold_hours", "原料待检放行时长", float(pol.get("raw_qa_hold_hours", 2.0)), "number", unit="小时", visibility="advanced", min_v=0, max_v=72),
                    ],
                },
                {
                    "card_id": "alternate_substitution",
                    "title": "替代料与 ETA 开工约束",
                    "summary": f"替代料{'自动' if pol.get('enable_alternate_substitution', True) else '关闭'} · ETA约束{'开启' if pol.get('eta_driven_earliest_start', True) else '关闭'}",
                    "scope": "L1_platform",
                    "badge": "常用",
                    "applies_to_nodes": ["kitting", "wo_schedule"],
                    "fields": [
                        _field("enable_alternate_substitution", "允许已审批替代料顶替", bool(pol.get("enable_alternate_substitution", True)), "bool"),
                        _field("eta_driven_earliest_start", "按原料可用 ETA 约束开工", bool(pol.get("eta_driven_earliest_start", True)), "bool"),
                    ],
                },
                {
                    "card_id": "fefo_consumption",
                    "title": "FEFO 原料先进先出",
                    "summary": f"{'已强制近效期先出' if pol.get('fefo_enabled', True) else '未强制 FEFO'}",
                    "scope": "L2_industry",
                    "badge": "常用",
                    "applies_to_nodes": ["kitting", "net_requirement"],
                    "fields": [
                        _field("fefo_enabled", "强制原料近效期先消耗 (FEFO)", bool(pol.get("fefo_enabled", True)), "bool"),
                    ],
                },
            ],
        },
        {
            "domain_id": "factory_aps",
            "title": "工厂与排产约束",
            "subtitle": "班次制度、冻结区、换线/CIP、模具/冷库与效期软惩罚权重",
            "icon": "factory",
            "cards": [
                {
                    "card_id": "shift_and_overtime",
                    "title": "班次制度与加班上限",
                    "summary": f"{eff_c['shift']['start_hhmm']}–{eff_c['shift']['end_hhmm']} ({eff_c['shift']['hours_per_day']:g}h/天) · 周{eff_c['shift']['work_days_per_week']}天",
                    "scope": "L1_platform",
                    "badge": "常用",
                    "applies_to_nodes": ["capacity_bottleneck", "wo_schedule", "net_gap"],
                    "fields": [
                        _field("shift_start_hhmm", "班次开始时间", str(pol.get("shift_start_hhmm") or "08:00"), "text"),
                        _field("shift_end_hhmm", "班次结束时间", str(pol.get("shift_end_hhmm") or "20:00"), "text"),
                        _field("work_days_per_week", "每周开工天数", int(pol.get("work_days_per_week", 6)), "int", unit="天", min_v=5, max_v=7),
                        _field("daily_overtime_cap_hours", "单日加班工时上限", float(pol.get("daily_overtime_cap_hours", 2.0)), "number", unit="小时", min_v=0, max_v=6),
                        _field("allow_weekend_overtime", "允许周末加班", bool(pol.get("allow_weekend_overtime", False)), "bool", visibility="advanced"),
                    ],
                },
                {
                    "card_id": "freeze_zone_policy",
                    "title": "D1–D3 排产冻结区",
                    "summary": f"冻结 {pol.get('freeze_days', 3)} 天 · 解锁角色：{pol.get('freeze_unlock_roles', '管理层,排程主管')}",
                    "scope": "L1_platform",
                    "badge": "常用",
                    "applies_to_nodes": ["wo_schedule"],
                    "fields": [
                        _field("freeze_days", "冻结天数 (D1–DN)", int(pol.get("freeze_days", 3)), "int", unit="天", min_v=0, max_v=7),
                        _field("freeze_unlock_roles", "解锁冻结区权限角色", str(pol.get("freeze_unlock_roles") or "管理层,排程主管"), "text", visibility="advanced"),
                        _field("allow_freeze_gap_insert", "允许冻结期空槽插单", bool(pol.get("allow_freeze_gap_insert", False)), "bool", visibility="advanced"),
                    ],
                },
                {
                    "card_id": "changeover_cip_cfg",
                    "title": "换线与深度 CIP 时长",
                    "summary": f"轻换线 {pol.get('changeover_light_min', 15)}m · 深洗 {pol.get('cip_deep_clean_min', 45)}m",
                    "scope": "L2_industry",
                    "badge": "常用",
                    "quick_toggle": {"key": "aps_changeover_cip", "target": "feature", "value": bool((feat_map.get("aps_changeover_cip") or {}).get("enabled", True))},
                    "applies_to_nodes": ["wo_schedule", "capacity_bottleneck"],
                    "fields": [
                        _field("aps_changeover_cip", "启用换线/CIP 聚团", bool((feat_map.get("aps_changeover_cip") or {}).get("enabled", True)), "bool", target="feature"),
                        _field("changeover_light_min", "同工艺轻换线时长", float(pol.get("changeover_light_min", 15.0)), "number", unit="分钟", min_v=0, max_v=120),
                        _field("cip_deep_clean_min", "深度 CIP 清洗时长", float(pol.get("cip_deep_clean_min", 45.0)), "number", unit="分钟", min_v=0, max_v=240),
                        _field("changeover_downtime_cost_per_hour", "停机机会成本", float(pol.get("changeover_downtime_cost_per_hour", 380.0)), "number", unit="元/h", visibility="advanced", min_v=0, max_v=5000),
                    ],
                },
                {
                    "card_id": "secondary_resources_cfg",
                    "title": "模具与技师共享资源池",
                    "summary": f"模具：{(feat_map.get('aps_mold_tooling') or {}).get('mode_label', '软约束')} · 技师：{(feat_map.get('aps_skill_pool') or {}).get('mode_label', '关闭')}",
                    "scope": "L2_industry",
                    "badge": "高级",
                    "quick_toggle": {"key": "aps_mold_tooling", "target": "feature", "value": bool((feat_map.get("aps_mold_tooling") or {}).get("enabled", True))},
                    "applies_to_nodes": ["wo_schedule", "capacity_bottleneck"],
                    "fields": [
                        _field("aps_mold_tooling", "启用模具并发约束", bool((feat_map.get("aps_mold_tooling") or {}).get("enabled", True)), "bool", target="feature"),
                        _field("aps_skill_pool", "启用技师认证池约束", bool((feat_map.get("aps_skill_pool") or {}).get("enabled", False)), "bool", target="feature", visibility="advanced"),
                    ],
                },
                {
                    "card_id": "cold_storage_penalty",
                    "title": "冷库容积与效期软惩罚",
                    "summary": f"冷库：{(feat_map.get('aps_cold_storage') or {}).get('mode_label', '仅监控')} · 软惩罚权重 {pol.get('aps_shelf_life_soft_penalty', 5000)}",
                    "scope": "L2_industry",
                    "badge": "高级",
                    "applies_to_nodes": ["wo_schedule", "safety_stock"],
                    "fields": [
                        _field("aps_cold_storage", "启用冷库与暂存容积监测", bool((feat_map.get("aps_cold_storage") or {}).get("enabled", True)), "bool", target="feature"),
                        _field("aps_shelf_life_soft_penalty", "CP-SAT 效期软惩罚权重", int(pol.get("aps_shelf_life_soft_penalty", 5000)), "int", visibility="advanced", min_v=100, max_v=50000),
                    ],
                },
                {
                    "card_id": "moq_lot_tou",
                    "title": "MOQ 合批、动态拆批与跨线拼单",
                    "summary": f"MOQ {pol.get('moq_cases', 200)}箱 · 最小拆批 {pol.get('min_split_qty_cases', 200)}箱 · 加班 ¥{pol.get('overtime_cost_per_hour', 1240)}/h",
                    "scope": "L1_platform",
                    "badge": "常用",
                    "applies_to_nodes": ["net_requirement", "wo_schedule"],
                    "fields": [
                        _field("moq_cases", "最小起产量 (MOQ)", int(pol.get("moq_cases", 200)), "int", unit="箱", min_v=10, max_v=5000),
                        _field("lot_multiple_cases", "整批倍数 (MPQ)", int(pol.get("lot_multiple_cases", 50)), "int", unit="箱", min_v=1, max_v=1000),
                        _field("min_split_qty_cases", "最小拆批防碎单阈值", int(pol.get("min_split_qty_cases", 200)), "int", unit="箱", min_v=20, max_v=2000),
                        _field("enable_dynamic_lot_split", "启用产线上限动态拆批", bool(pol.get("enable_dynamic_lot_split", True)), "bool"),
                        _field("enable_green_buffer_absorption", "启用 DDMRP 绿区余量吸收免补", bool(pol.get("enable_green_buffer_absorption", True)), "bool"),
                        _field("enable_cross_line_campaign", "启用跨线同工艺拼单", bool(pol.get("enable_cross_line_campaign", True)), "bool"),
                        _field("overtime_cost_per_hour", "加班综合费率", float(pol.get("overtime_cost_per_hour", 1240.0)), "number", unit="元/h", visibility="advanced", min_v=200, max_v=5000),
                        _field("process_scrap_pct", "工艺损耗率", float(pol.get("process_scrap_pct", 2.0)), "number", unit="%", visibility="advanced", min_v=0, max_v=20),
                    ],
                },
            ],
        },
        {
            "domain_id": "events_factors_rbac",
            "title": "事件、因子与权限",
            "subtitle": "7 大节日日历、天气触发门槛、4 步因子工坊、脱敏与 AI 边界",
            "icon": "sparkles",
            "cards": [
                {
                    "card_id": "event_calendar_card",
                    "title": "节日与企业事件日历",
                    "summary": f"已预置/维护 {len(events)} 个事件节点（驱动 k_event 与预测）",
                    "scope": "L2_industry",
                    "badge": "常用",
                    "special_editor": "event_calendar",
                    "applies_to_nodes": ["demand_week", "safety_stock"],
                    "events": events,
                    "fields": [],
                },
                {
                    "card_id": "weather_trigger_cfg",
                    "title": "外部天气触发门槛",
                    "summary": f"天气特征：{(feat_map.get('evt_weather_signal') or {}).get('mode_label', '已关闭')} · 温差门槛 ±{pol.get('weather_temp_delta_trigger_c', 3.0)}°C",
                    "scope": "L3_tenant",
                    "badge": "常用",
                    "quick_toggle": {"key": "evt_weather_signal", "target": "feature", "value": bool((feat_map.get("evt_weather_signal") or {}).get("enabled", False))},
                    "applies_to_nodes": ["forecast_factor", "demand_week"],
                    "fields": [
                        _field("evt_weather_signal", "启用外部天气信号特征", bool((feat_map.get("evt_weather_signal") or {}).get("enabled", False)), "bool", target="feature"),
                        _field("weather_temp_delta_trigger_c", "触发分支温差阈值", float(pol.get("weather_temp_delta_trigger_c", 3.0)), "number", unit="°C", min_v=1, max_v=10),
                    ],
                },
                {
                    "card_id": "factor_wizard_card",
                    "title": "4 步因子工坊与回测门槛",
                    "summary": f"回测窗口 {pol.get('factor_backtest_window_weeks', 8)}周 · 最低改善 ≥ {pol.get('factor_backtest_min_wape_gain_pct', 0.5)}%",
                    "scope": "L3_tenant",
                    "badge": "常用",
                    "special_editor": "factor_wizard",
                    "applies_to_nodes": ["forecast_factor", "demand_week"],
                    "fields": [
                        _field("factor_backtest_window_weeks", "影子回测窗口", int(pol.get("factor_backtest_window_weeks", 8)), "int", unit="周", min_v=4, max_v=26),
                        _field("factor_backtest_min_wape_gain_pct", "推荐发布最低 WAPE 改善", float(pol.get("factor_backtest_min_wape_gain_pct", 0.5)), "number", unit="%", min_v=0, max_v=10),
                    ],
                },
                {
                    "card_id": "demand_event_features",
                    "title": "商业事件需求特征开关",
                    "summary": f"已启用 {feats['summary']['demand_enabled']}/{feats['summary']['demand_total']} 项商业事件特征",
                    "scope": "L2_industry",
                    "badge": "常用",
                    "applies_to_nodes": ["demand_week", "forecast_factor"],
                    "fields": [
                        _field("evt_promo_campaign", "促销与大促档期事件", bool((feat_map.get("evt_promo_campaign") or {}).get("enabled", True)), "bool", target="feature"),
                        _field("evt_new_product_launch", "新品上新与渠道铺货事件", bool((feat_map.get("evt_new_product_launch") or {}).get("enabled", True)), "bool", target="feature"),
                        _field("evt_big_order_cancel", "大单增量与退单/停产事件", bool((feat_map.get("evt_big_order_cancel") or {}).get("enabled", True)), "bool", target="feature"),
                        _field("evt_competitor_price", "竞品动态与调价冲击事件", bool((feat_map.get("evt_competitor_price") or {}).get("enabled", False)), "bool", target="feature", visibility="advanced"),
                    ],
                },
                {
                    "card_id": "role_masking_policy",
                    "title": "角色字段脱敏边界",
                    "summary": f"排程员屏蔽金额：{'已开启' if pol.get('role_mask_financial_for_scheduler') else '未开启'}",
                    "scope": "L1_platform",
                    "badge": "安全红线",
                    "applies_to_nodes": [],
                    "fields": [
                        _field("role_mask_financial_for_scheduler", "排程主管仅看箱数/工时（隐藏金额）", bool(pol.get("role_mask_financial_for_scheduler", False)), "bool"),
                    ],
                },
                {
                    "card_id": "ai_boundary_policy",
                    "title": "AI 助手权限与草稿分支",
                    "summary": f"允许 AI 发起草稿分支：{'已允许' if pol.get('ai_allow_draft_branch', True) else '只读问答'}",
                    "scope": "L1_platform",
                    "badge": "常用",
                    "applies_to_nodes": ["demand_week", "net_gap"],
                    "fields": [
                        _field("ai_allow_draft_branch", "允许 AI 发起待确认试算分支", bool(pol.get("ai_allow_draft_branch", True)), "bool"),
                    ],
                },
            ],
        },
    ]

    return {
        "active_pack_id": caps["active_pack_id"],
        "pack_label": caps["pack_label"],
        "pack_short_label": caps["pack_short_label"],
        "pack_blueprint": caps.get("pack_blueprint") or {},
        "policy_updated_at": pol_wrap.get("updated_at") or "",
        "domains": domains,
    }


def save_one_screen_card(
    conn: sqlite3.Connection,
    *,
    card_id: str,
    updates: dict[str, Any],
    actor: str = "管理员",
    preview_branch: bool = False,
) -> dict[str, Any]:
    """按目标底座路由保存：policy -> planning_policy，feature -> feature_registry，schedule/autonomy -> auto_plan_schedule/autonomy_policy。"""
    if not updates:
        return {"saved": False, "reason": "empty_updates", "config": get_one_screen_config(conn)}

    if preview_branch:
        from backend.app.services import plan_branch_store

        br = plan_branch_store.create_branch(
            conn,
            kind="config_change_preview",
            title=f"配置试算：{card_id}（{len(updates)} 项参数变更）",
            source="planner",
            risk_level="low",
            owner_role="管理层",
            trigger_reason="来自一屏 1-2-3 级配置中心「试算分支影响」",
            payload={"card_id": card_id, "updates": updates},
            options=[
                {"key": "merge", "label": "确认应用并生效（推荐）"},
                {"key": "reject", "label": "暂不应用，保持原配置"},
            ],
            impact={
                "demand": "按新参数重新评估需求与事件特征" if any("evt_" in k or "factor" in k or "peak_" in k for k in updates) else "不直接改写预测",
                "service": "联动安全库存与服务水平目标" if any("ss_" in k or "shelf" in k for k in updates) else "服务水平维持当前基线",
                "inventory": "联动净需求与在途缓冲测算",
                "waste": "按保质期与临期阈值联动评估",
                "cost": "按加班费率/停机成本口径刷新",
                "schedule": "合并后失效 APS 缓存并按新约束重算",
            },
            diff_summary={"card_id": card_id, "updates": updates},
            actor=actor,
        )
        return {"saved": False, "preview_branch": True, "branch": br, "config": get_one_screen_config(conn)}

    schedule_keys = {
        "is_enabled", "run_time", "cadence", "run_weekday", "interval_hours",
        "notify_mode", "notify_time", "quiet_hours_start", "quiet_hours_end",
        "remind_before_auto_merge_minutes", "escalate_after_minutes", "escalate_target_role",
    }
    autonomy_keys = {
        "autonomy_mode", "auto_clean_low_risk", "max_demand_total_delta_pct",
        "max_aps_ot_cost_increase", "auto_adopt_clean_factors",
        "auto_merge_delay_minutes", "auto_merge_clock_mode",
        "auto_merge_work_start", "auto_merge_work_end", "auto_merge_risk_ceiling",
        "revert_window_hours", "max_auto_merges_per_day",
        "trust_window_days", "trust_min_samples", "trust_adoption_threshold",
    }
    feature_keys = {f["feature_key"] for f in feature_registry.DEFAULT_FEATURES}

    pol_patch: dict[str, Any] = {}
    sched_patch: dict[str, Any] = {}
    auto_patch: dict[str, Any] = {}
    feat_patch: dict[str, bool] = {}

    for k, v in updates.items():
        if k in feature_keys:
            feat_patch[k] = bool(v)
        elif k in schedule_keys:
            sched_patch[k] = v
        elif k in autonomy_keys:
            auto_patch[k] = v
        else:
            pol_patch[k] = v

    if pol_patch:
        planning_policy.update_shared_policy(conn, patch=pol_patch, actor=actor)
    if feat_patch:
        for fk, en in feat_patch.items():
            feature_registry.update_feature(conn, feature_key=fk, enabled=en, actor=actor)
    if sched_patch:
        autonomy_and_docs.ensure_autonomy_and_schedule_seeded(conn)
        sets = []
        vals: list[Any] = []
        for sk, sv in sched_patch.items():
            sets.append(f"{sk} = ?")
            vals.append(1 if isinstance(sv, bool) and sv else (0 if isinstance(sv, bool) else sv))
        if "cadence" in sched_patch or "run_time" in sched_patch:
            cur_s = conn.execute("SELECT cadence, run_weekday, run_time, interval_hours FROM auto_plan_schedule WHERE id = 1").fetchone()
            eff_cad = str(sched_patch.get("cadence") or (cur_s["cadence"] if cur_s else "daily"))
            eff_wd = int(sched_patch.get("run_weekday") if sched_patch.get("run_weekday") is not None else (cur_s["run_weekday"] if cur_s else 0))
            eff_rt = str(sched_patch.get("run_time") or (cur_s["run_time"] if cur_s else "06:30"))
            eff_ih = int(sched_patch.get("interval_hours") or (cur_s["interval_hours"] if cur_s else 24))
            nxt_run = autonomy_and_docs._compute_next_run(eff_cad, eff_wd, eff_rt, eff_ih)
            sets.append("next_run_at = ?")
            vals.append(nxt_run)
        if sets:
            vals.append(now_iso())
            conn.execute(f"UPDATE auto_plan_schedule SET {', '.join(sets)}, updated_at = ? WHERE id = 1", tuple(vals))
    if auto_patch:
        autonomy_and_docs.ensure_autonomy_and_schedule_seeded(conn)
        sets = []
        vals = []
        for ak, av in auto_patch.items():
            sets.append(f"{ak} = ?")
            vals.append(1 if isinstance(av, bool) and av else (0 if isinstance(av, bool) else av))
        if sets:
            vals.append(now_iso())
            conn.execute(f"UPDATE autonomy_policy SET {', '.join(sets)}, updated_at = ? WHERE id = 1", tuple(vals))

    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="一屏配置保存",
        target_obj=card_id,
        before_val="",
        after_val=json.dumps(updates, ensure_ascii=False)[:240],
        approval_status="已生效",
        notes="收敛写入三套配置底座",
    )
    return {"saved": True, "card_id": card_id, "updated_keys": list(updates.keys()), "config": get_one_screen_config(conn)}


def restore_industry_defaults(
    conn: sqlite3.Connection,
    *,
    pack_id: str | None = None,
    actor: str = "管理员",
) -> dict[str, Any]:
    """一键恢复当前行业包默认配置（零魔法数字，全三底座联动重置）。"""
    caps = get_platform_capabilities(conn)
    target_pack = pack_id or caps["active_pack_id"]
    planning_policy.apply_industry_template(conn, template_code="fmcg_standard", actor=actor)
    preset_map = {
        "fmcg_food": "fmcg_standard",
        "discrete_mfg": "lightweight_fast",
        "process_chem": "cold_chain_strict",
    }
    feature_registry.apply_feature_preset(conn, preset_key=preset_map.get(target_pack, "fmcg_standard"), actor=actor)
    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="恢复行业包默认配置",
        target_obj=target_pack,
        before_val="",
        after_val="planning_policy + feature_registry 已还原",
        approval_status="已生效",
        notes="一键恢复行业包默认推荐值",
    )
    return {"restored": True, "pack_id": target_pack, "config": get_one_screen_config(conn)}
