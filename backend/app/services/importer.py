"""数据中台导入引擎：支持标准 7 份制造 Excel 全量导入与企业自传 CSV/XLSX 增量接入。"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import math
import re
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import openpyxl

from backend.app.config import get_settings
from backend.app.db.adapter import list_tables
from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso
from backend.app.services.shelf_life import material_min_shelf_life, sku_min_shelf_life

_LOG = logging.getLogger(__name__)


def _upsert(
    conn: sqlite3.Connection,
    table: str,
    cols: tuple[str, ...],
    conflict_cols: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    """标准跨方言 Upsert（SQLite 3.24+ & PostgreSQL 15+ 通用 ON CONFLICT DO UPDATE）。"""
    placeholders = ",".join("?" for _ in cols)
    col_list = ", ".join(cols)
    conflict_list = ", ".join(conflict_cols)
    update_cols = [c for c in cols if c not in conflict_cols]
    if update_cols:
        set_clause = ", ".join(f"{c}=excluded.{c}" for c in update_cols)
        sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) ON CONFLICT({conflict_list}) DO UPDATE SET {set_clause}"
    else:
        sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) ON CONFLICT({conflict_list}) DO NOTHING"
    conn.execute(sql, values)


def _str(val: Any, default: str = "") -> str:
    if val is None:
        return default
    if isinstance(val, str) and val.startswith("="):
        return default
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, date):
        return val.isoformat()
    text = str(val).strip()
    return text if text else default


def _float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    if isinstance(val, str):
        s = val.strip()
        if not s or s.startswith("=") or s in ("—", "-", "N/A"):
            return default
        s = s.replace(",", "").replace("%", "")
        try:
            return float(s)
        except ValueError:
            return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _maybe_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, str):
        s = val.strip()
        if not s or s.startswith("=") or s in ("—", "-", "N/A"):
            return None
        s = s.replace(",", "").replace("%", "")
        try:
            return float(s)
        except ValueError:
            return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _int(val: Any, default: int = 0) -> int:
    return int(round(_float(val, float(default))))


def _month_of(week_start: str) -> str:
    """按周起始日归属月（与 00_数据字典与校验 一致：12周 = 2026-12 / 2027-01 / 2027-02）。"""
    if not week_start or len(week_start) < 7:
        return ""
    # 2026-12-28 归属 2026-12（4周月：12/07,12/14,12/21,12/28）；2027-01-04~25 为 2027-01；2027-02-01~22 为 2027-02
    return week_start[:7]


def _read_sheet_dicts(wb: openpyxl.Workbook, sheet_name: str) -> list[dict[str, Any]]:
    if sheet_name not in wb.sheetnames:
        return []
    ws = wb[sheet_name]
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [str(c).strip() if c is not None else "" for c in rows[0]]
    out: list[dict[str, Any]] = []
    for raw in rows[1:]:
        if not any(c is not None for c in raw):
            continue
        item = {headers[i]: (raw[i] if i < len(raw) else None) for i in range(len(headers)) if headers[i]}
        out.append(item)
    return out


def _clear_domain_tables(conn: sqlite3.Connection) -> None:
    """清空 v1–v14 全部业务域表并刷新写版本号（严禁清空不可变 audit_logs 与 local_users）。"""
    tables = [
        # v1–v6 核心基础与计划表
        "factories", "production_lines", "skus", "channels", "materials", "bom_items",
        "changeover_matrix", "shifts_calendar", "sales_history", "factor_pool",
        "factor_values", "factor_logs", "model_pool", "sku_model_selection",
        "forecast_baseline", "factor_contributions", "demand_events", "event_weekly_impacts",
        "forecast_versions", "channel_distribution", "line_weekly_calendar", "downtime_events",
        "material_inventory", "finished_goods_inventory", "sales_orders", "work_orders",
        "work_order_reports", "urgent_orders", "deviation_causes", "sop_scenarios",
        "sop_advices", "aps_constraints", "whatif_options", "review_todos",
        "knowledge_rules", "data_sources", "io_configs", "cleaning_logs",
        "pipeline_batches", "pipeline_steps",
        # v7–v14 扩展主数据、多仓、批次、工艺节拍、配额、排程、治理与版本表
        "warehouses", "freight_matrix", "warehouse_sku_stock", "sku_warehouse_split",
        "processes", "process_line_compat", "sku_line_rates", "routing_operations",
        "sku_changeover_matrix", "sku_unit_conversions", "sku_analog_map",
        "sku_inventory_params", "sku_profiles", "sku_profile_revisions",
        "sku_consensus_overrides", "sop_consensus", "sop_consensus_split", "sop_publish_log",
        "safety_stock_schedules", "safety_stock_borrows", "material_safety_overrides",
        "material_alternates", "alt_bom_rules", "alt_bom_approvals",
        "inventory_lots", "finished_goods_batches", "sales_shipments",
        "mes_production_reports", "stock_ledger", "qms_quality_holds",
        "channel_shelf_life_rules", "customer_shelf_life_rules", "channel_eligibility_rules",
        "shortage_allocations", "atp_soft_pegs", "drp_transit_orders",
        "active_aps_meta", "active_aps_schedule", "aps_wo_interventions",
        "line_daily_calendar", "aps_stability_locks", "aps_load_profile_state",
        "aps_draft_runs", "demand_draft_runs", "cleaning_draft_runs",
        "secondary_resources", "sku_secondary_requirements", "bom_stage_precedence",
        "storage_buffers", "equipment_mttr_history", "equipment_spare_parts",
        "scrap_replenish_orders", "subcontract_orders", "subcontractor_calendars",
        "pending_work_orders", "procurement_requisitions",
        "plan_versions", "operation_snapshots", "sandbox_sessions", "sandbox_saved_scenarios",
        "gov_quarantine", "gov_change_requests", "gov_recon_daily", "gov_wms_stock",
        "gov_shadow_runs", "gov_policies", "gov_flags", "gov_unit_conversions",
        "cockpit_alert_resolutions", "notification_states",
        "weather_cache", "weather_demand_adjustments",
        "industry_intel_batches", "industry_intel_items",
        "connector_outbox", "connector_sync_logs", "ingestion_jobs",
        "system_seed_flags",
    ]
    existing_tables = set(list_tables(conn))
    # 严禁清空 audit_logs 与 local_users，保留全部不可篡改审计追踪链与认证账号
    for tbl in tables:
        if tbl in existing_tables:
            conn.execute(f"DELETE FROM {tbl}")
    bump_write_version(conn)
    from backend.app.db import migrations as _mig
    from backend.app.services import aps_enterprise_constraints as _aec, inventory_truth as _it

    _aec._V13_ENSURED_DBS.clear()
    _it._LOTS_SEEDED_DBS.clear()
    _mig._STAGE3_ENSURED_DBS.clear()
    _mig._V15_2_ENSURED_DBS.clear()


def import_seed_workbooks(
    conn: sqlite3.Connection,
    seed_dir: Path | str | None = None,
    *,
    reset: bool = True,
) -> dict[str, Any]:
    """全量导入 E:\\new\\数据\\ 下的 01~07 Excel，并确定性计算所有公式派生列。"""
    settings = get_settings()
    base_dir = Path(seed_dir) if seed_dir is not None else settings.seed_data_dir
    if not base_dir.is_dir():
        raise FileNotFoundError(f"未找到标准数据集目录：{base_dir}")

    if reset:
        _clear_domain_tables(conn)

    counts: dict[str, int] = {}

    # ------------------------------------------------------------------
    # 01_主数据.xlsx
    # ------------------------------------------------------------------
    wb1 = openpyxl.load_workbook(base_dir / "01_主数据.xlsx", data_only=False)
    try:
        rows = _read_sheet_dicts(wb1, "工厂")
        for r in rows:
            _upsert(
                conn,
                "factories",
                ("factory_code", "factory_name", "location", "lines_text", "planner", "timezone", "status"),
                ("factory_code",),
                (_str(r.get("工厂编码")), _str(r.get("工厂名称")), _str(r.get("所在地")),
                 _str(r.get("产线")), _str(r.get("计划负责人")), _str(r.get("时区"), "Asia/Shanghai"),
                 _str(r.get("状态"), "启用")),
            )
        counts["factories"] = len(rows)

        rows = _read_sheet_dicts(wb1, "产线")
        for r in rows:
            wk_days = _int(r.get("每周工作日"), 6)
            h_day = _float(r.get("每日工时"), 8.0)
            std_rate = _float(r.get("标准产出率"), 100.0)
            eff_ratio = _float(r.get("有效产出率"), 0.95)
            _upsert(
                conn,
                "production_lines",
                ("line_code", "line_name", "factory_code", "category", "shift_text", "workdays_per_wk", "hours_per_day",
                 "weekly_hours", "std_rate", "eff_ratio", "net_rate", "changeover_min", "status", "notes"),
                ("line_code",),
                (_str(r.get("产线")), _str(r.get("产线名称")), _str(r.get("工厂")),
                 _str(r.get("品类")), _str(r.get("班次")), wk_days, h_day,
                 round(wk_days * h_day, 2), std_rate, eff_ratio,
                 round(std_rate * eff_ratio, 2), _float(r.get("换SKU分钟"), 15.0),
                 _str(r.get("状态"), "启用"), _str(r.get("备注"))),
            )
        counts["production_lines"] = len(rows)

        rows = _read_sheet_dicts(wb1, "SKU主数据")
        for r in rows:
            _upsert(
                conn,
                "skus",
                ("sku_id", "sku_name", "brand", "category", "main_channel", "second_channel", "main_channel_share",
                 "main_line", "factory_code", "unit", "shelf_life_days", "launch_date", "demand_class", "owner",
                 "status", "seasonality_amp", "confidence_band", "notes"),
                ("sku_id",),
                (_str(r.get("SKU")), _str(r.get("商品名称")), _str(r.get("品牌")),
                 _str(r.get("品类")), _str(r.get("主渠道")), _str(r.get("第二渠道")),
                 _float(r.get("主渠道占比"), 1.0), _str(r.get("主产线")), _str(r.get("工厂")),
                 _str(r.get("单位"), "箱"), _int(r.get("保质期天"), 180), _str(r.get("上市日期")),
                 _str(r.get("需求分类"), "A-X"), _str(r.get("负责人")), _str(r.get("状态"), "在售"),
                 _float(r.get("季节性幅度"), 0.0), _float(r.get("置信带宽"), 0.15), _str(r.get("备注"))),
            )
        counts["skus"] = len(rows)

        rows = _read_sheet_dicts(wb1, "渠道")
        for r in rows:
            _upsert(
                conn,
                "channels",
                ("channel_name", "description", "order_trait", "data_source", "owner"),
                ("channel_name",),
                (_str(r.get("渠道")), _str(r.get("渠道说明")), _str(r.get("订单特征")),
                 _str(r.get("数据来源")), _str(r.get("负责人"))),
            )
        counts["channels"] = len(rows)

        rows = _read_sheet_dicts(wb1, "物料主数据")
        for r in rows:
            _upsert(
                conn,
                "materials",
                ("material_id", "material_name", "unit", "supplier", "lead_time_days", "safety_stock", "moq", "notes"),
                ("material_id",),
                (_str(r.get("物料")), _str(r.get("物料描述")), _str(r.get("单位"), "kg"),
                 _str(r.get("供应商")), _int(r.get("提前期天"), 7), _float(r.get("安全库存"), 0.0),
                 _float(r.get("最小起订量"), 0.0), _str(r.get("备注"))),
            )
        counts["materials"] = len(rows)

        rows = _read_sheet_dicts(wb1, "BOM")
        for r in rows:
            _upsert(
                conn,
                "bom_items",
                ("sku_id", "sku_name", "material_id", "material_name", "unit", "usage_per_unit", "notes"),
                ("sku_id", "material_id"),
                (_str(r.get("SKU")), _str(r.get("商品名称")), _str(r.get("物料")),
                 _str(r.get("物料描述")), _str(r.get("单位")), _float(r.get("单耗"), 0.0),
                 _str(r.get("备注"))),
            )
        counts["bom_items"] = len(rows)

        rows = _read_sheet_dicts(wb1, "换线矩阵")
        for r in rows:
            _upsert(
                conn,
                "changeover_matrix",
                ("scenario", "duration_min", "description", "applicable"),
                ("scenario",),
                (_str(r.get("换线场景")), _float(r.get("时长分钟"), 15.0),
                 _str(r.get("说明")), _str(r.get("适用"))),
            )
        counts["changeover_matrix"] = len(rows)

        rows = _read_sheet_dicts(wb1, "班次与日历")
        for r in rows:
            conn.execute(
                "INSERT INTO shifts_calendar (item_type, name, time_span, scope, overtime_ok, status, notes) VALUES (?,?,?,?,?,?,?)",
                (_str(r.get("类型")), _str(r.get("名称")), _str(r.get("时间或时长")),
                 _str(r.get("涉及范围")), _str(r.get("是否可加班"), "否"),
                 _str(r.get("状态"), "生效"), _str(r.get("备注"))),
            )
        counts["shifts_calendar"] = len(rows)
    finally:
        wb1.close()

    # ------------------------------------------------------------------
    # 02_需求历史与预测.xlsx
    # ------------------------------------------------------------------
    wb2 = openpyxl.load_workbook(base_dir / "02_需求历史与预测.xlsx", data_only=False)
    try:
        rows = _read_sheet_dicts(wb2, "历史销量")
        for r in rows:
            raw_qty = _maybe_float(r.get("原始销量"))
            clean_adj = _float(r.get("清洗调整"), 0.0)
            actual_qty = None if raw_qty is None else round(raw_qty + clean_adj, 2)
            conn.execute(
                """
                INSERT INTO sales_history
                (week_start, week_end, sku_id, sku_name, category, channel, order_qty,
                 raw_qty, clean_adj, actual_qty, stockout_days, is_duplicate, quality_flag, anomaly_note)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (_str(r.get("周起始")), _str(r.get("周结束")), _str(r.get("SKU")),
                 _str(r.get("商品名称")), _str(r.get("品类")), _str(r.get("渠道")),
                 _maybe_float(r.get("订单量")), raw_qty, clean_adj, actual_qty,
                 _int(r.get("断货天数"), 0), _str(r.get("是否重复"), "否"),
                 _str(r.get("数据质量标记"), "正常"), _str(r.get("异常说明"))),
            )
        counts["sales_history"] = len(rows)

        rows = _read_sheet_dicts(wb2, "因子贡献")
        for r in rows:
            delta = _float(r.get("贡献件数"), 0.0)
            direction = "正向" if delta > 0 else ("负向" if delta < 0 else "无")
            conn.execute(
                """
                INSERT INTO factor_contributions
                (week_start, sku_id, sku_name, factor_name, factor_type, delta_qty, direction, notes)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (_str(r.get("周起始")), _str(r.get("SKU")), _str(r.get("商品名称")),
                 _str(r.get("因子")), _str(r.get("因子类型")), delta, direction, _str(r.get("说明"))),
            )
        counts["factor_contributions"] = len(rows)

        # 事件周影响先入库，便于汇总计算人工事件 total_impact
        impact_rows = _read_sheet_dicts(wb2, "事件周影响")
        impact_sum_by_event: dict[str, float] = {}
        for r in impact_rows:
            eid = _str(r.get("事件ID"))
            dq = _float(r.get("影响件数"), 0.0)
            impact_sum_by_event[eid] = impact_sum_by_event.get(eid, 0.0) + dq
            conn.execute(
                """
                INSERT INTO event_weekly_impacts
                (event_id, week_start, week_end, sku_id, delta_qty, status, event_type, notes)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (eid, _str(r.get("周起始")), _str(r.get("周结束")), _str(r.get("SKU")),
                 dq, _str(r.get("状态"), "待审核"), _str(r.get("事件类型")), _str(r.get("备注"))),
            )
        counts["event_weekly_impacts"] = len(impact_rows)

        event_rows = _read_sheet_dicts(wb2, "人工事件")
        for r in event_rows:
            eid = _str(r.get("事件ID"))
            _upsert(
                conn,
                "demand_events",
                ("event_id", "event_type", "sku_id", "sku_name", "start_week", "end_week", "total_impact",
                 "owner", "reason", "created_at", "source", "status", "review_todo_id", "ai_advice_id", "notes"),
                ("event_id",),
                (eid, _str(r.get("事件类型")), _str(r.get("SKU")), _str(r.get("商品名称")),
                 _str(r.get("影响周起")), _str(r.get("影响周止")),
                 round(impact_sum_by_event.get(eid, 0.0), 2),
                 _str(r.get("负责人")), _str(r.get("原因")), _str(r.get("录入时间")),
                 _str(r.get("来源"), "人工录入"), _str(r.get("状态"), "待审核"),
                 _str(r.get("关联审核")), _str(r.get("AI建议ID")), _str(r.get("备注"))),
            )
        counts["demand_events"] = len(event_rows)

        # 当前预测表里带精确的 月度归属 映射（12周归3个月）
        cur_rows = _read_sheet_dicts(wb2, "当前预测")
        month_map: dict[tuple[str, str], str] = {}
        for r in cur_rows:
            month_map[(_str(r.get("SKU")), _str(r.get("周起始")))] = _str(r.get("月度归属"))

        base_rows = _read_sheet_dicts(wb2, "统计基线")
        for r in base_rows:
            ws_str = _str(r.get("周起始"))
            sku_id = _str(r.get("SKU"))
            m_key = month_map.get((sku_id, ws_str)) or _month_of(ws_str)
            _upsert(
                conn,
                "forecast_baseline",
                ("version", "week_start", "week_end", "month_key", "sku_id", "sku_name", "category", "main_channel",
                 "baseline_qty", "ci_lower", "ci_upper", "ci_level", "selected_model", "history_weeks", "backtest_wape", "notes"),
                ("version", "sku_id", "week_start"),
                ("v1.0", ws_str, _str(r.get("周结束")), m_key, sku_id, _str(r.get("商品名称")),
                 _str(r.get("品类")), _str(r.get("主渠道")), _float(r.get("统计基线"), 0.0),
                 _float(r.get("置信下限"), 0.0), _float(r.get("置信上限"), 0.0),
                 _str(r.get("置信水平"), "80%"), _str(r.get("选中模型")),
                 _int(r.get("历史周数"), 12), _maybe_float(r.get("回测WAPE")), _str(r.get("备注"))),
            )
        counts["forecast_baseline"] = len(base_rows)

        dist_rows = _read_sheet_dicts(wb2, "渠道铺货")
        for r in dist_rows:
            cov = _int(r.get("覆盖终端数"), 0)
            act = _int(r.get("动销终端数"), 0)
            conn.execute(
                """
                INSERT INTO channel_distribution
                (week_start, week_end, channel, covered_stores, active_stores, active_rate, channel_inv, notes)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (_str(r.get("周起始")), _str(r.get("周结束")), _str(r.get("渠道")),
                 cov, act, round(act / cov, 4) if cov > 0 else 0.0,
                 _float(r.get("渠道库存件"), 0.0), _str(r.get("备注"))),
            )
        counts["channel_distribution"] = len(dist_rows)

        ver_rows = _read_sheet_dicts(wb2, "预测版本")
        for r in ver_rows:
            bw = _maybe_float(r.get("基线WAPE"))
            aw = _maybe_float(r.get("调整后WAPE"))
            fva = round(bw - aw, 2) if (bw is not None and aw is not None) else None
            _upsert(
                conn,
                "forecast_versions",
                ("version", "batch_id", "published_at", "trigger_by", "scope_text", "event_count",
                 "baseline_wape", "adjusted_wape", "fva", "status", "notes"),
                ("version",),
                (_str(r.get("版本")), _str(r.get("批次")), _str(r.get("发布时间")),
                 _str(r.get("触发原因")), _str(r.get("覆盖范围")), _int(r.get("人工事件数"), 0),
                 bw, aw, fva, _str(r.get("状态"), "已发布"), _str(r.get("备注"))),
            )
        counts["forecast_versions"] = len(ver_rows)
    finally:
        wb2.close()

    # ------------------------------------------------------------------
    # 03_因子与模型.xlsx
    # ------------------------------------------------------------------
    wb3 = openpyxl.load_workbook(base_dir / "03_因子与模型.xlsx", data_only=False)
    try:
        rows = _read_sheet_dicts(wb3, "因子池")
        for r in rows:
            _upsert(
                conn,
                "factor_pool",
                ("factor_name", "factor_type", "is_whitelisted", "correlation", "vif", "verdict",
                 "verdict_reason", "verdict_date", "owner", "affected_models", "notes"),
                ("factor_name",),
                (_str(r.get("因子")), _str(r.get("因子类型")),
                 1 if _str(r.get("是否白名单")) == "是" else 0,
                 _maybe_float(r.get("相关性")), _maybe_float(r.get("VIF")),
                 _str(r.get("判定")), _str(r.get("判定依据")), _str(r.get("判定时间")),
                 _str(r.get("负责人")), _str(r.get("影响模型")), _str(r.get("备注"))),
            )
        counts["factor_pool"] = len(rows)

        rows = _read_sheet_dicts(wb3, "因子值样例")
        for r in rows:
            conn.execute(
                """
                INSERT INTO factor_values
                (week_start, week_end, sku_id, sku_name, factor_name, value, unit, data_source, is_missing, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (_str(r.get("周起始")), _str(r.get("周结束")), _str(r.get("SKU")),
                 _str(r.get("商品名称")), _str(r.get("因子")), _maybe_float(r.get("值")),
                 _str(r.get("单位")), _str(r.get("数据来源")), _str(r.get("缺失标记"), "否"),
                 _str(r.get("备注"))),
            )
        counts["factor_values"] = len(rows)

        rows = _read_sheet_dicts(wb3, "模型池")
        for r in rows:
            _upsert(
                conn,
                "model_pool",
                ("model_name", "model_type", "scenario", "backtest_wape", "backtest_mae", "train_time", "status", "notes"),
                ("model_name",),
                (_str(r.get("模型")), _str(r.get("类型")), _str(r.get("适用场景")),
                 _maybe_float(r.get("回测WAPE")), _maybe_float(r.get("回测MAE")),
                 _str(r.get("训练时长")), _str(r.get("状态")), _str(r.get("备注"))),
            )
        counts["model_pool"] = len(rows)

        rows = _read_sheet_dicts(wb3, "SKU择优")
        for r in rows:
            wb_val = _maybe_float(r.get("回测WAPE基线"))
            we_val = _maybe_float(r.get("回测WAPE含事件"))
            fva = round(wb_val - we_val, 1) if (wb_val is not None and we_val is not None) else None
            _upsert(
                conn,
                "sku_model_selection",
                ("sku_id", "sku_name", "selected_model", "wape_baseline", "wape_with_events", "fva", "mae",
                 "runner_up_model", "runner_up_wape", "selection_reason", "history_weeks",
                 "bias_baseline", "bias_with_events", "degrade_note", "notes"),
                ("sku_id",),
                (_str(r.get("SKU")), _str(r.get("商品名称")), _str(r.get("选中模型")),
                 wb_val, we_val, fva, _maybe_float(r.get("回测MAE")),
                 _str(r.get("备选模型")), _maybe_float(r.get("备选WAPE")),
                 _str(r.get("择优依据")), _int(r.get("历史周数"), 12),
                 _maybe_float(r.get("回测偏差基线")), _maybe_float(r.get("回测偏差含事件")),
                 _str(r.get("降级说明")), _str(r.get("备注"))),
            )
        counts["sku_model_selection"] = len(rows)

        rows = _read_sheet_dicts(wb3, "因子入池日志")
        for r in rows:
            conn.execute(
                """
                INSERT INTO factor_logs
                (logged_at, factor_name, correlation, vif, verdict, reason, trigger_by, owner, batch_id)
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (_str(r.get("时间")), _str(r.get("因子")), _maybe_float(r.get("相关性")),
                 _maybe_float(r.get("VIF")), _str(r.get("判定")), _str(r.get("依据")),
                 _str(r.get("触发方式")), _str(r.get("负责人")), _str(r.get("影响批次"))),
            )
        counts["factor_logs"] = len(rows)
    finally:
        wb3.close()

    # ------------------------------------------------------------------
    # 04_供应与产能.xlsx
    # ------------------------------------------------------------------
    wb4 = openpyxl.load_workbook(base_dir / "04_供应与产能.xlsx", data_only=False)
    try:
        rows = _read_sheet_dicts(wb4, "产线周历")
        for r in rows:
            h_day = _float(r.get("每日工时"), 8.0)
            base_wd = _int(r.get("基础工作日"), 6)
            hol_off = _int(r.get("节假日停机天数"), 0)
            act_wd = max(0, base_wd - hol_off)
            plan_down = _float(r.get("计划停机工时"), 0.0)
            unplan_down = _float(r.get("计划外停机工时"), 0.0)
            avail_h = max(0.0, h_day * act_wd - plan_down - unplan_down)
            std_rate = _float(r.get("标准产出率"), 100.0)
            eff_ratio = _float(r.get("有效产出率"), 0.95)
            net_rate = round(std_rate * eff_ratio, 4)
            theo_cap = round(avail_h * std_rate, 2)
            eff_cap = round(avail_h * net_rate, 2)
            ws_str = _str(r.get("周起始"))
            m_key = _str(r.get("月度归属")) or _month_of(ws_str)
            _upsert(
                conn,
                "line_weekly_calendar",
                ("factory_code", "line_code", "line_name", "week_start", "week_end", "shift_text",
                 "hours_per_day", "base_workdays", "holiday_off_days", "actual_workdays",
                 "planned_downtime_h", "unplanned_down_h", "available_hours", "std_rate", "eff_ratio",
                 "net_rate", "theoretical_cap", "effective_cap", "month_key", "notes"),
                ("line_code", "week_start"),
                (_str(r.get("工厂")), _str(r.get("产线")), _str(r.get("产线名称")),
                 ws_str, _str(r.get("周结束")), _str(r.get("班次")), h_day, base_wd, hol_off,
                 act_wd, plan_down, unplan_down, round(avail_h, 2), std_rate, eff_ratio,
                 round(net_rate, 2), theo_cap, eff_cap, m_key, _str(r.get("备注"))),
            )
        counts["line_weekly_calendar"] = len(rows)

        rows = _read_sheet_dicts(wb4, "停机保养")
        for r in rows:
            conn.execute(
                """
                INSERT INTO downtime_events
                (line_code, down_type, start_date, end_date, impact_h, reason, is_planned, approver, notes)
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (_str(r.get("产线")), _str(r.get("类型")), _str(r.get("开始日期")),
                 _str(r.get("结束日期")), _float(r.get("影响工时"), 0.0), _str(r.get("原因")),
                 _str(r.get("是否计划内"), "是"), _str(r.get("审批人")), _str(r.get("备注"))),
            )
        counts["downtime_events"] = len(rows)

        rows = _read_sheet_dicts(wb4, "物料与库存")
        for r in rows:
            on_hand = _float(r.get("现有库存"), 0.0)
            safety = _float(r.get("安全库存"), 0.0)
            in_transit = _float(r.get("在途数量"), 0.0)
            pw_dem = _float(r.get("计划周需求"), 0.0)
            pw_gap = max(0.0, round(pw_dem - on_hand - in_transit, 2))
            status = "缺料" if pw_gap > 0 else ("低于安全库存" if on_hand < safety else "充足")
            jan_dem = _float(r.get("1月毛需求"), 0.0)
            jan_gap = max(0.0, round(jan_dem - on_hand - in_transit, 2))
            mid = _str(r.get("物料"))
            mtype = _str(r.get("物料类型"), "原料")
            _upsert(
                conn,
                "material_inventory",
                ("material_id", "material_name", "material_type", "unit", "on_hand", "safety_stock",
                 "in_transit", "eta_date", "lead_time_days", "supplier", "plan_week_demand",
                 "plan_week_gap", "status", "jan_gross_demand", "jan_net_gap", "time_risk", "notes",
                 "min_shelf_life_days"),
                ("material_id",),
                (mid, _str(r.get("物料名称")), mtype,
                 _str(r.get("单位"), "kg"), on_hand, safety, in_transit, _str(r.get("在途到货日")),
                 _int(r.get("供应周期"), 7), _str(r.get("供应商")), pw_dem, pw_gap, status,
                 jan_dem, jan_gap, _str(r.get("计划周时间风险")), _str(r.get("备注")),
                 material_min_shelf_life(mid, mtype)),
            )
        counts["material_inventory"] = len(rows)

        rows = _read_sheet_dicts(wb4, "成品库存")
        for r in rows:
            oh = _float(r.get("现有库存"), 0.0)
            avg_wk = _float(r.get("周均需求"), 0.0)
            cov_wk = round(oh / avg_wk, 2) if avg_wk > 0 else 0.0
            status = "无需求" if avg_wk <= 0 else ("不足1周" if cov_wk < 1 else ("1-2周" if cov_wk < 2 else "充足"))
            sid = _str(r.get("SKU"))
            _upsert(
                conn,
                "finished_goods_inventory",
                ("sku_id", "sku_name", "on_hand", "in_transit", "safety_stock", "avg_wk_demand",
                 "coverage_weeks", "status", "notes", "min_shelf_life_days"),
                ("sku_id",),
                (sid, _str(r.get("商品名称")), oh, _float(r.get("在途数量"), 0.0),
                 _float(r.get("安全库存"), 0.0), avg_wk, cov_wk, status, _str(r.get("备注")),
                 sku_min_shelf_life(sid, None)),
            )
        counts["finished_goods_inventory"] = len(rows)
    finally:
        wb4.close()

    # ------------------------------------------------------------------
    # 05_订单与工单.xlsx
    # ------------------------------------------------------------------
    wb5 = openpyxl.load_workbook(base_dir / "05_订单与工单.xlsx", data_only=False)
    try:
        rows = _read_sheet_dicts(wb5, "销售订单")
        for r in rows:
            _upsert(
                conn,
                "sales_orders",
                ("order_id", "customer", "channel", "sku_id", "sku_name", "qty", "unit", "order_date",
                 "due_date", "priority", "order_type", "status", "linked_mo", "notes"),
                ("order_id",),
                (_str(r.get("订单号")), _str(r.get("客户")), _str(r.get("渠道")),
                 _str(r.get("SKU")), _str(r.get("商品名称")), _float(r.get("数量"), 0.0),
                 _str(r.get("单位"), "箱"), _str(r.get("下单日")), _str(r.get("交期")),
                 _str(r.get("优先级"), "中"), _str(r.get("订单类型"), "常规单"),
                 _str(r.get("状态"), "待排产"), _str(r.get("关联工单")), _str(r.get("备注"))),
            )
        counts["sales_orders"] = len(rows)

        rows = _read_sheet_dicts(wb5, "生产工单")
        for r in rows:
            ph = _float(r.get("计划工时"), 0.0)
            sh = _float(r.get("名义换线工时"), 0.25)
            nr = _float(r.get("净产出率"), 95.0)
            raw_qty = _maybe_float(r.get("计划数量"))
            plan_qty = raw_qty if raw_qty is not None else round((ph - sh) * nr / 10.0) * 10.0
            _upsert(
                conn,
                "work_orders",
                ("mo_id", "sku_id", "sku_name", "line_code", "line_name", "factory_code", "plan_qty", "plan_hours",
                 "setup_hours", "net_rate", "due_date", "priority", "is_frozen", "kitting_status", "shortage_detail",
                 "mat_demand_total", "mat_gap_total", "max_gap_ratio", "freeze_note", "notes"),
                ("mo_id",),
                (_str(r.get("工单号")), _str(r.get("SKU")), _str(r.get("商品名称")),
                 _str(r.get("产线")), _str(r.get("产线名称")), _str(r.get("工厂")),
                 max(0.0, plan_qty), ph, sh, nr, _str(r.get("交期")), _str(r.get("优先级"), "中"),
                 1 if _str(r.get("是否冻结")) == "是" else 0,
                 _str(r.get("齐套状态"), "齐套"), _str(r.get("缺料明细")),
                 _float(r.get("物料需求合计"), 0.0), _float(r.get("物料缺口合计"), 0.0),
                 _float(r.get("最大缺口比例"), 0.0), _str(r.get("冻结说明")), _str(r.get("备注"))),
            )
        counts["work_orders"] = len(rows)

        rows = _read_sheet_dicts(wb5, "工单报工")
        for r in rows:
            ph = _float(r.get("计划工时"), 0.0)
            ah = _float(r.get("实际工时"), 0.0)
            pq = _float(r.get("计划数量"), 0.0)
            aq = _float(r.get("实际数量"), 0.0)
            ot_flag = _str(r.get("排程准时"), "是")
            _upsert(
                conn,
                "work_order_reports",
                ("mo_id", "sku_id", "sku_name", "line_code", "line_name", "week_start", "week_end",
                 "plan_hours", "actual_hours", "dev_hours", "plan_qty", "actual_qty", "achieve_rate",
                 "dev_cause", "on_time_flag", "on_time_label", "notes"),
                ("mo_id",),
                (_str(r.get("工单号")), _str(r.get("SKU")), _str(r.get("商品名称")),
                 _str(r.get("产线")), _str(r.get("产线名称")), _str(r.get("周起始")),
                 _str(r.get("周结束")), ph, ah, round(ph - ah, 2), pq, aq,
                 round(aq / pq, 4) if pq > 0 else 0.0, _str(r.get("偏差原因")),
                 ot_flag, "准时" if ot_flag == "是" else "延期", _str(r.get("备注"))),
            )
        counts["work_order_reports"] = len(rows)

        rows = _read_sheet_dicts(wb5, "插单记录")
        for r in rows:
            _upsert(
                conn,
                "urgent_orders",
                ("insert_id", "order_id", "sku_id", "sku_name", "qty", "inserted_at", "orig_due_date",
                 "new_due_date", "affected_mos", "impact_summary", "action_plan", "status", "notes"),
                ("insert_id",),
                (_str(r.get("插单号")), _str(r.get("关联订单")), _str(r.get("SKU")),
                 _str(r.get("商品名称")), _float(r.get("数量"), 0.0), _str(r.get("插入时间")),
                 _str(r.get("原交期")), _str(r.get("新交期")), _str(r.get("影响工单")),
                 _str(r.get("影响评估")), _str(r.get("处置方式")), _str(r.get("状态"), "待决策"),
                 _str(r.get("备注"))),
            )
        counts["urgent_orders"] = len(rows)

        rows = _read_sheet_dicts(wb5, "执行偏差原因")
        total_lost = sum(_float(r.get("损失工时"), 0.0) for r in rows)
        for r in rows:
            lost = _float(r.get("损失工时"), 0.0)
            _upsert(
                conn,
                "deviation_causes",
                ("cause_code", "category", "description", "occurrences", "lost_hours", "share",
                 "improvement", "owner_dept", "linked_mos"),
                ("cause_code",),
                (_str(r.get("原因代码")), _str(r.get("原因类别")), _str(r.get("原因描述")),
                 _int(r.get("发生次数"), 0), lost,
                 round(lost / total_lost, 4) if total_lost > 0 else 0.0,
                 _str(r.get("改进措施")), _str(r.get("责任部门")), _str(r.get("关联工单"))),
            )
        counts["deviation_causes"] = len(rows)
    finally:
        wb5.close()

    # ------------------------------------------------------------------
    # 06_产销协同与排产.xlsx
    # ------------------------------------------------------------------
    wb6 = openpyxl.load_workbook(base_dir / "06_产销协同与排产.xlsx", data_only=False)
    try:
        rows = _read_sheet_dicts(wb6, "场景对比")
        cost_map = {"S0 基准": 0.0, "S1 加班扩能": 18.6, "S2 外协装盒": 32.0, "S3 需求延交": 4.5}
        otd_map = {"S0 基准": 84.5, "S1 加班扩能": 93.8, "S2 外协装盒": 96.2, "S3 需求延交": 86.0}
        for r in rows:
            name = _str(r.get("场景"))
            dem = _float(r.get("需求"), 0.0)
            cap = _float(r.get("产能"), 0.0)
            gap = round(cap - dem, 1)
            gap_rate = round(gap / dem, 4) if dem > 0 else 0.0
            _upsert(
                conn,
                "sop_scenarios",
                ("scenario_name", "description", "demand_qty", "capacity_qty", "gap_qty", "gap_rate",
                 "key_change", "conclusion", "extra_cost", "est_otd", "is_selected"),
                ("scenario_name",),
                (name, _str(r.get("场景说明")), dem, cap, gap, gap_rate,
                 _str(r.get("关键变化")), _str(r.get("结论")),
                 cost_map.get(name, 0.0), otd_map.get(name, 90.0),
                 1 if "S1" in name else 0),
            )
        counts["sop_scenarios"] = len(rows)

        # 生成与 06 数据严格对齐的 S&OP 处置建议
        advices = [
            ("ADV-01", "L4 礼盒线 1 月周日加班 + 班后加班（月增 120h）", "L4 1 月需求 23,400 箱 vs 有效产能 12,403 箱，加班可补 +7,752 箱，性价比最高", "缺口 -7,752 箱", "+18.6 万"),
            ("ADV-02", "礼盒装盒工序外协 8,000 箱（仅包装工序）", "保留厂内浇注与质检，仅外协装盒，可基本消化 1 月礼盒缺口", "缺口 -8,000 箱", "+32.0 万"),
            ("ADV-03", "糖果 L1 / 饮料 L3 富余产能承接跨品类包装辅助", "1 月糖果余量 +570 箱、饮料余量 +960 箱，需评估 40 分钟跨品类换线与模具匹配", "产能 +1,530 箱", "+3.2 万"),
            ("ADV-04", "提前 4 周锁定酥心糖基料与凤梨馅安全库存", "1 月礼盒与糕点高峰前锁料，避免缺料导致工单进入待排队列", "齐套率 +10%", "库存占用可控"),
        ]
        for aid, title, detail, gain, cost in advices:
            _upsert(
                conn,
                "sop_advices",
                ("advice_id", "title", "detail", "gain_text", "cost_text", "status", "adopted_at"),
                ("advice_id",),
                (aid, title, detail, gain, cost, "待采纳", ""),
            )

        rows = _read_sheet_dicts(wb6, "约束与权重")
        for r in rows:
            _upsert(
                conn,
                "aps_constraints",
                ("item_name", "item_type", "value_num", "unit", "description", "is_editable", "is_enabled", "impact_note"),
                ("item_name",),
                (_str(r.get("项目")), _str(r.get("类型")), _float(r.get("取值"), 0.0),
                 _str(r.get("单位")), _str(r.get("说明")),
                 1 if _str(r.get("是否可调"), "是") == "是" else 0,
                 1, _str(r.get("调整影响"))),
            )
        counts["aps_constraints"] = len(rows)

        rows = _read_sheet_dicts(wb6, "what-if备选")
        for r in rows:
            _upsert(
                conn,
                "whatif_options",
                ("option_name", "insert_id", "description", "due_impact", "cost_impact",
                 "material_impact", "recommendation", "conclusion"),
                ("option_name",),
                (_str(r.get("备选")), _str(r.get("关联插单")), _str(r.get("方案说明")),
                 _str(r.get("交期影响")), _float(r.get("成本影响"), 0.0),
                 _str(r.get("缺料影响")), _str(r.get("推荐度")), _str(r.get("结论"))),
            )
        counts["whatif_options"] = len(rows)
    finally:
        wb6.close()

    # ------------------------------------------------------------------
    # 07_异常审核与运维.xlsx
    # ------------------------------------------------------------------
    wb7 = openpyxl.load_workbook(base_dir / "07_异常审核与运维.xlsx", data_only=False)
    try:
        rows = _read_sheet_dicts(wb7, "审核待办")
        for r in rows:
            _upsert(
                conn,
                "review_todos",
                ("todo_id", "todo_type", "title", "linked_obj", "priority", "submitter", "submitted_at",
                 "ai_advice", "status", "handler", "handled_at", "conclusion", "feedback_rule"),
                ("todo_id",),
                (_str(r.get("待办号")), _str(r.get("类型")), _str(r.get("标题")),
                 _str(r.get("关联对象")), _str(r.get("优先级"), "中"), _str(r.get("提交人")),
                 _str(r.get("提交时间")), _str(r.get("AI 建议")), _str(r.get("状态"), "待审核"),
                 _str(r.get("处理人")), _str(r.get("处理时间")), _str(r.get("处理结论")),
                 _str(r.get("回流规则"))),
            )
        counts["review_todos"] = len(rows)

        rows = _read_sheet_dicts(wb7, "数据清洗日志")
        for r in rows:
            conn.execute(
                """
                INSERT INTO cleaning_logs
                (batch_id, step_name, target_obj, rule_name, row_count, before_val, after_val, adj_val, status, logged_at, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (_str(r.get("批次")), _str(r.get("清洗步骤")), _str(r.get("对象")),
                 _str(r.get("规则")), _int(r.get("影响行数"), 0), _str(r.get("处理前")),
                 _str(r.get("处理后")), _str(r.get("调整量")), _str(r.get("状态"), "已处理"),
                 _str(r.get("处理时间")), _str(r.get("备注"))),
            )
        counts["cleaning_logs"] = len(rows)

        rows = _read_sheet_dicts(wb7, "批次记录")
        for r in rows:
            _upsert(
                conn,
                "pipeline_batches",
                ("batch_id", "batch_type", "started_at", "ended_at", "duration", "status",
                 "input_desc", "output_desc", "anomaly_cnt", "notes"),
                ("batch_id",),
                (_str(r.get("批次")), _str(r.get("类型")), _str(r.get("开始时间")),
                 _str(r.get("结束时间")), _str(r.get("耗时")), _str(r.get("状态"), "成功"),
                 _str(r.get("输入")), _str(r.get("输出")), _int(r.get("异常数"), 0), _str(r.get("备注"))),
            )
        counts["pipeline_batches"] = len(rows)

        rows = _read_sheet_dicts(wb7, "流水线步骤")
        for r in rows:
            conn.execute(
                """
                INSERT INTO pipeline_steps
                (batch_id, step_no, step_name, status, duration_ms, input_rows, output_rows, anomaly_msg, notes)
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (_str(r.get("批次")), _int(r.get("步骤序号"), 0), _str(r.get("步骤名称")),
                 _str(r.get("状态"), "成功"), _int(r.get("耗时"), 0),
                 _int(r.get("输入行数"), 0), _int(r.get("输出行数"), 0),
                 _str(r.get("异常")), _str(r.get("备注"))),
            )
        counts["pipeline_steps"] = len(rows)

        rows = _read_sheet_dicts(wb7, "规则知识库")
        for r in rows:
            conn.execute(
                """
                INSERT INTO knowledge_rules
                (rule_id, category, description, condition, action, source, created_at, status, hit_count, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(rule_id) DO UPDATE SET
                    category=excluded.category, description=excluded.description, condition=excluded.condition,
                    action=excluded.action, source=excluded.source, created_at=excluded.created_at,
                    status=excluded.status, hit_count=excluded.hit_count, notes=excluded.notes
                """,
                (_str(r.get("规则号")), _str(r.get("规则类别")), _str(r.get("规则描述")),
                 _str(r.get("触发条件")), _str(r.get("处置动作")), _str(r.get("来源"), "系统内置"),
                 _str(r.get("入库时间")), _str(r.get("生效状态"), "生效"),
                 _int(r.get("命中次数"), 0), _str(r.get("备注"))),
            )
        counts["knowledge_rules"] = len(rows)

        rows = _read_sheet_dicts(wb7, "审计日志")
        existing_audits = int(conn.execute("SELECT COUNT(*) AS c FROM audit_logs").fetchone()["c"])
        if existing_audits == 0:
            from backend.app.services.data_foundation import normalize_unit_text

            for r in rows:
                conn.execute(
                    """
                    INSERT INTO audit_logs
                    (logged_at, actor, action_type, target_obj, before_val, after_val, approval_status, notes)
                    VALUES (?,?,?,?,?,?,?,?)
                    """,
                    (_str(r.get("时间")), _str(r.get("操作人")), _str(r.get("操作类型")),
                     _str(r.get("对象")), normalize_unit_text(_str(r.get("变更前"))),
                     normalize_unit_text(_str(r.get("变更后"))),
                     _str(r.get("审批状态"), "已生效"), normalize_unit_text(_str(r.get("备注")))),
                )
        counts["audit_logs"] = len(rows)

        rows = _read_sheet_dicts(wb7, "数据源")
        for r in rows:
            st = _str(r.get("状态"), "正常")
            _upsert(
                conn,
                "data_sources",
                ("source_name", "source_type", "mode", "frequency", "last_sync", "status", "owner", "is_enabled", "notes"),
                ("source_name",),
                (_str(r.get("数据源")), _str(r.get("类型")), _str(r.get("接入方式")),
                 _str(r.get("更新频率")), _str(r.get("最近同步")), st,
                 _str(r.get("负责人")), 0 if st in ("停用", "待接入") else 1, _str(r.get("备注"))),
            )
        counts["data_sources"] = len(rows)

        rows = _read_sheet_dicts(wb7, "导入导出配置")
        for r in rows:
            _upsert(
                conn,
                "io_configs",
                ("config_name", "io_type", "mode", "file_format", "scope_text", "schedule", "target", "status", "notes"),
                ("config_name",),
                (_str(r.get("配置项")), _str(r.get("类型")), _str(r.get("方式")),
                 _str(r.get("格式")), _str(r.get("范围")), _str(r.get("频率或时间")),
                 _str(r.get("目标")), _str(r.get("状态"), "启用"), _str(r.get("备注"))),
            )
        counts["io_configs"] = len(rows)
    finally:
        wb7.close()

    # 初始化企业全局配置
    _upsert(
        conn,
        "enterprise_config",
        ("id", "enterprise_name", "industry_tpl", "planning_mode", "planning_cycle", "timezone",
         "as_of_date", "active_batch_id", "active_version", "active_sop_scene", "active_aps_plan", "updated_at"),
        ("id",),
        (1, "东莞鼎峰食品有限公司", "食品饮料", "MTS 为主 + 礼盒 MTO", "周滚动 + 月度 S&OP",
         "Asia/Shanghai", "2026-12-07", "B20261207-03", "v1.0", "S1 加班扩能", "方案C", now_iso()),
    )

    _upsert(
        conn,
        "meta",
        ("key", "value", "updated_at"),
        ("key",),
        ("seed_imported_at", now_iso(), now_iso()),
    )
    bump_write_version(conn)
    return {"status": "ok", "seed_dir": str(base_dir), "counts": counts}


def _norm_header(text: Any) -> str:
    return re.sub(r"[\s_\-()（）]+", "", str(text or "").strip().lower())


UPLOAD_SALES_ALIASES: dict[str, tuple[str, ...]] = {
    "sku_id": ("sku_id", "sku", "sku编码", "商品编码", "货号", "品号", "物料编号", "产品编码", "item_code", "product_id"),
    "sku_name": ("sku_name", "商品名称", "品名", "产品名称", "名称"),
    "category": ("category", "品类", "类别", "产品品类"),
    "week_start": ("week_start", "week", "week_start_date", "周起始", "周起始日", "日期", "date", "order_date", "销售日期", "出库日期", "下单日期", "单据日期", "周次"),
    "week_end": ("week_end", "week_ending", "周结束", "周结束日"),
    "actual_qty": ("actual_qty", "raw_qty", "原始销量", "销量", "实际销量", "实绩", "销售数量", "数量", "qty", "quantity", "sales_qty", "sale_amount", "sales_amount", "sales"),
    "warehouse_code": ("warehouse_code", "warehouse", "仓库编码", "仓库", "仓码", "仓库代码", "库位", "发货仓库"),
    "order_qty": ("order_qty", "订单量", "订单数量"),
    "clean_adj": ("clean_adj", "清洗调整"),
    "stockout_days": ("stockout_days", "断货天数", "缺货天数", "无货天数"),
    "channel": ("channel", "sales_channel", "渠道", "销售渠道", "平台", "大区"),
    "unit": ("unit", "单位", "计量单位"),
    "is_duplicate": ("is_duplicate", "是否重复"),
    "quality_flag": ("quality_flag", "数据质量标记"),
    "anomaly_note": ("anomaly_note", "异常说明", "备注"),
}


def resolve_upload_columns(headers: list[str]) -> dict[str, str]:
    norm_headers = {_norm_header(h): str(h).strip() for h in headers if str(h or "").strip()}
    mapping: dict[str, str] = {}
    used_headers: set[str] = set()
    for target, aliases in UPLOAD_SALES_ALIASES.items():
        for alias in aliases:
            h = norm_headers.get(_norm_header(alias))
            if h and h not in used_headers:
                mapping[target] = h
                used_headers.add(h)
                break
    return mapping


def _parse_upload_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s:
        return None
    s = s.split("T")[0].split(" ")[0].replace("/", "-").replace(".", "-")
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y-%m"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _parse_upload_number(val: Any) -> float | None:
    from backend.app.services.finance_math import parse_strict_number

    num, err, _ = parse_strict_number(val)
    return None if err is not None else num


def ensure_quarantine_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS gov_quarantine (
            item_id TEXT PRIMARY KEY,
            detected_at TEXT NOT NULL DEFAULT '',
            source_system TEXT NOT NULL DEFAULT '',
            entity TEXT NOT NULL DEFAULT '',
            issue TEXT NOT NULL DEFAULT '',
            raw_value TEXT NOT NULL DEFAULT '',
            expected_value TEXT NOT NULL DEFAULT '',
            affected_rows INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT '待处置',
            owner TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            resolved_at TEXT NOT NULL DEFAULT ''
        )
        """
    )


def record_quarantine_row(
    conn: sqlite3.Connection,
    *,
    item_id: str,
    source_system: str,
    entity: str,
    issue: str,
    raw_value: str,
    expected_value: str,
    affected_rows: int = 1,
    owner: str = "数据管理员",
    note: str = "",
    raw_json: str = "",
    target_table: str = "sales_history",
    batch_ref: str = "",
) -> str:
    """统一脏数据隔离落库：写入治理中心隔离队列，同一问题指纹幂等覆盖不重复膨胀。"""
    ensure_quarantine_table(conn)
    ts = now_iso()
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(gov_quarantine)").fetchall()}
    has_ext = "raw_json" in cols
    exists = conn.execute("SELECT 1 FROM gov_quarantine WHERE item_id = ?", (item_id,)).fetchone()
    if exists:
        if has_ext:
            conn.execute(
                """
                UPDATE gov_quarantine
                SET detected_at = ?, source_system = ?, entity = ?, issue = ?, raw_value = ?,
                    expected_value = ?, affected_rows = ?, owner = ?, note = ?, raw_json = ?,
                    target_table = ?, batch_ref = ?, status = '待处置', resolved_at = '', fixed_json = ''
                WHERE item_id = ?
                """,
                (ts, source_system, entity, issue, raw_value[:4000], expected_value[:300], affected_rows, owner, note[:500],
                 raw_json[:8000], target_table, batch_ref, item_id),
            )
        else:
            conn.execute(
                """
                UPDATE gov_quarantine
                SET detected_at = ?, source_system = ?, entity = ?, issue = ?, raw_value = ?,
                    expected_value = ?, affected_rows = ?, owner = ?, note = ?
                WHERE item_id = ?
                """,
                (ts, source_system, entity, issue, raw_value[:500], expected_value[:300], affected_rows, owner, note[:500], item_id),
            )
    else:
        if has_ext:
            conn.execute(
                """
                INSERT INTO gov_quarantine
                (item_id, detected_at, source_system, entity, issue, raw_value, expected_value,
                 affected_rows, status, owner, note, resolved_at, raw_json, target_table, batch_ref)
                VALUES (?,?,?,?,?,?,?,?, '待处置', ?, ?, '', ?, ?, ?)
                """,
                (item_id, ts, source_system, entity, issue, raw_value[:4000], expected_value[:300], affected_rows, owner, note[:500],
                 raw_json[:8000], target_table, batch_ref),
            )
        else:
            conn.execute(
                """
                INSERT INTO gov_quarantine
                (item_id, detected_at, source_system, entity, issue, raw_value, expected_value,
                 affected_rows, status, owner, note, resolved_at)
                VALUES (?,?,?,?,?,?,?,?, '待处置', ?, ?, '')
                """,
                (item_id, ts, source_system, entity, issue, raw_value[:500], expected_value[:300], affected_rows, owner, note[:500]),
            )
    return item_id


def _sku_spike_stats(conn: sqlite3.Connection) -> dict[str, tuple[float, float]]:
    vals: dict[str, list[float]] = defaultdict(list)
    for r in conn.execute(
        "SELECT sku_id, raw_qty FROM sales_history WHERE is_duplicate = '否' AND raw_qty IS NOT NULL AND raw_qty > 0 AND COALESCE(stockout_days, 0) < 5"
    ).fetchall():
        vals[str(r["sku_id"])].append(float(r["raw_qty"]))
    out: dict[str, tuple[float, float]] = {}
    for sid, arr in vals.items():
        if len(arr) >= 4:
            mean = sum(arr) / len(arr)
            var = sum((x - mean) ** 2 for x in arr) / max(1, len(arr) - 1)
            out[sid] = (mean, math.sqrt(max(0.0, var)))
    return out


def import_uploaded_sales_file(
    conn: sqlite3.Connection,
    filename: str,
    content: bytes,
    *,
    actor: str = "计划员",
) -> dict[str, Any]:
    """企业历史销量上传（Validate → Quarantine → Upsert → Recompute）：
    兼容中英文标准列名，非法日期/未知 SKU/负值/极端 3σ 尖峰/重复行一律入隔离表，
    合格行按 (sku_id, 周一, channel) 业务自然键幂等 Upsert，并回写缺货还原需求值。
    """
    from backend.app.services import cleaning

    ext = Path(filename).suffix.lower()
    rows: list[dict[str, Any]] = []
    if ext == ".csv":
        text = None
        for enc in ("utf-8-sig", "gb18030", "gbk", "utf-8"):
            try:
                text = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("无法识别 CSV 文件编码，请保存为 UTF-8 或 GBK 编码")
        reader = csv.DictReader(io.StringIO(text))
        rows = [{str(k or "").strip(): v for k, v in r.items() if str(k or "").strip()} for r in reader]
    elif ext in (".xlsx", ".xlsm"):
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
        try:
            sheet_name = "历史销量" if "历史销量" in wb.sheetnames else wb.sheetnames[0]
            rows = _read_sheet_dicts(wb, sheet_name)
        finally:
            wb.close()
    else:
        raise ValueError(f"不支持的文件格式：{ext}（请上传 .csv 或 .xlsx）")

    rows = [r for r in rows if any(str(v or "").strip() for v in r.values())]
    if not rows:
        raise ValueError("上传文件为空，没有可导入的数据行")

    headers = []
    for r in rows[:5]:
        for k in r.keys():
            if k not in headers:
                headers.append(k)
    col_map = resolve_upload_columns(headers)
    if "sku_id" not in col_map or "week_start" not in col_map or "actual_qty" not in col_map:
        missing = [c for c in ("sku_id", "week_start", "actual_qty") if c not in col_map]
        raise ValueError(f"缺少必要列映射：{', '.join(missing)}（需包含 SKU、周起始/日期、实际销量/销量，支持中英文表头）")

    sku_lookup = {
        str(r["sku_id"]): (str(r["sku_name"] or r["sku_id"]), str(r["category"] or "通用"), str(r["main_channel"] or "默认渠道"))
        for r in conn.execute("SELECT sku_id, sku_name, category, main_channel FROM skus").fetchall()
    }
    spike_stats = _sku_spike_stats(conn)
    ts = now_iso()
    batch_id = f"UP{ts[:10].replace('-', '')}-{hashlib.sha1(content[:2048] + filename.encode('utf-8')).hexdigest()[:6].upper()}"

    def cell(row: dict[str, Any], target: str) -> Any:
        h = col_map.get(target)
        return row.get(h) if h else None

    accepted: list[dict[str, Any]] = []
    quarantine_items: list[dict[str, Any]] = []
    seen_keys: dict[tuple[str, str, str], int] = {}
    summary = {
        "missing_field": 0,
        "invalid_date": 0,
        "unknown_sku": 0,
        "invalid_qty": 0,
        "negative_qty": 0,
        "invalid_unit": 0,
        "missing_warehouse": 0,
        "unknown_warehouse": 0,
        "extreme_spike": 0,
        "duplicate_row": 0,
    }

    def quarantine(row_no: int, code: str, sku: str, week_raw: str, reason: str, raw_row: dict[str, Any]) -> None:
        summary[code] = summary.get(code, 0) + 1
        preview = {str(k): str(v)[:40] for k, v in list(raw_row.items())[:8]}
        json_dumps = json.dumps({str(k): (None if v is None else str(v)) for k, v in raw_row.items()}, ensure_ascii=False)
        seed = repr(sorted((str(k), str(v)) for k, v in raw_row.items()))
        item_id = "Q-IMP-" + hashlib.sha1(f"{filename}|{row_no}|{seed}|{reason}".encode("utf-8")).hexdigest()[:12].upper()
        record_quarantine_row(
            conn,
            item_id=item_id,
            source_system="ERP/CSV上传",
            entity=f"{filename} · 第 {row_no} 行 · {sku or '未知 SKU'}",
            issue=reason,
            raw_value=json_dumps[:4000],
            expected_value="日期合法 / 已登记 SKU / 销量≥0 / 仓码与单位有效 / 非极端尖峰 / 无重复",
            note=f"批量上传自动隔离（批次 {batch_id}）；预览：{preview}",
            raw_json=json_dumps,
            target_table="sales_history",
            batch_ref=batch_id,
        )
        quarantine_items.append({"row_no": row_no, "sku_id": sku or "—", "week_start": week_raw, "reason": reason, "code": code, "item_id": item_id})

    for idx, r in enumerate(rows, start=2):
        sku_raw = cell(r, "sku_id")
        week_raw_obj = cell(r, "week_start")
        sku_id = str(sku_raw or "").strip().upper()
        week_raw = str(week_raw_obj or "").strip()
        if not sku_id:
            quarantine(idx, "missing_field", "", week_raw, "缺少 SKU 编码", r)
            continue
        if not week_raw:
            quarantine(idx, "missing_field", sku_id, "", "缺少周起始/日期", r)
            continue
        if sku_id not in sku_lookup:
            quarantine(idx, "unknown_sku", sku_id, week_raw, f"未知 SKU「{sku_id}」：主数据未登记，已拦截不入历史销量", r)
            continue
        dt = _parse_upload_date(week_raw_obj)
        if dt is None:
            quarantine(idx, "invalid_date", sku_id, week_raw, f"日期格式非法「{week_raw}」：无法解析为合法日期", r)
            continue
        qty = _parse_upload_number(cell(r, "actual_qty"))
        if qty is None:
            quarantine(idx, "invalid_qty", sku_id, week_raw, "销量缺失或非数值", r)
            continue
        if qty < 0:
            quarantine(idx, "negative_qty", sku_id, week_raw, f"销量为负值 {qty:g} 箱：退货冲减须走红冲/清洗流程（KB-003）", r)
            continue

        # WP-13: 必须先执行单位换算 to_base_qty()，再在统一基础单位（箱）口径下做上下限与 3σ 异常尖峰检测！
        unit_raw = cell(r, "unit")
        unit_txt = str(unit_raw or "").strip()
        base_qty = qty
        if unit_txt:
            try:
                from backend.app.services import config_center as _cc_units

                base_qty = _cc_units.to_base_qty(conn, sku_id, qty, unit_txt)
            except ValueError as exc:
                quarantine(idx, "invalid_unit", sku_id, week_raw, f"单位无法换算：{exc}", r)
                continue
            if base_qty < 0:
                quarantine(idx, "negative_qty", sku_id, week_raw, f"单位换算后销量为负值 {base_qty:g} 箱", r)
                continue

        if base_qty > 100000.0:
            quarantine(idx, "extreme_spike", sku_id, week_raw, f"极端尖峰：换算后销量 {base_qty:,.0f} 箱超过单周合理上限 100,000 箱（KB-004）", r)
            continue
        stats = spike_stats.get(sku_id)
        if stats is not None:
            mean, std = stats
            upper = mean + 3.0 * std
            # 同时要求超过历史均值 2.5 倍才判极端尖峰，避免把正常旺季促销误杀为脏数据
            if base_qty > upper and base_qty > mean * 2.5:
                quarantine(
                    idx, "extreme_spike", sku_id, week_raw,
                    f"极端尖峰：换算后销量 {base_qty:,.0f} 箱超过历史均值+3σ 上限 {upper:,.0f} 箱（KB-004）", r,
                )
                continue
        # 仓库校验：出现仓库列时缺仓码/未知仓码必须隔离，避免无归属库存入账
        wh_col = col_map.get("warehouse_code")
        if wh_col:
            wh_txt = str(cell(r, "warehouse_code") or "").strip().upper()
            if not wh_txt:
                quarantine(idx, "missing_warehouse", sku_id, week_raw, "缺仓库码（无法归属库位）", r)
                continue
            exists_wh = conn.execute("SELECT 1 FROM warehouses WHERE warehouse_code = ?", (wh_txt,)).fetchone()
            if exists_wh is None:
                quarantine(idx, "unknown_warehouse", sku_id, week_raw, f"仓库码「{wh_txt}」未在主数据登记", r)
                continue
        channel = str(cell(r, "channel") or "").strip() or sku_lookup[sku_id][2] or "默认渠道"
        wk = (dt - timedelta(days=dt.weekday())).isoformat()
        biz_key = (sku_id, wk, channel)
        if biz_key in seen_keys:
            quarantine(
                idx, "duplicate_row", sku_id, week_raw,
                f"文件内重复行：与第 {seen_keys[biz_key]} 行同 SKU / 周 / 渠道，已拦截", r,
            )
            continue
        seen_keys[biz_key] = idx

        sku_name = str(cell(r, "sku_name") or "").strip() or sku_lookup[sku_id][0]
        category = str(cell(r, "category") or "").strip() or sku_lookup[sku_id][1]
        stock_raw = _parse_upload_number(cell(r, "stockout_days"))
        stockout_days = max(0, min(7, int(stock_raw))) if stock_raw is not None else 0
        order_qty_raw = _parse_upload_number(cell(r, "order_qty"))
        if order_qty_raw is None or order_qty_raw < 0:
            order_qty = base_qty
        elif unit_txt:
            from backend.app.services import config_center as _cc_units

            order_qty = _cc_units.to_base_qty(conn, sku_id, order_qty_raw, unit_txt)
        else:
            order_qty = order_qty_raw
        wk_end_raw = cell(r, "week_end")
        wk_end_dt = _parse_upload_date(wk_end_raw)
        wk_end = (wk_end_dt or (date.fromisoformat(wk) + timedelta(days=6))).isoformat()
        accepted.append(
            {
                "row_no": idx,
                "sku_id": sku_id,
                "sku_name": sku_name,
                "category": category,
                "week_start": wk,
                "week_end": wk_end,
                "channel": channel,
                "qty": round(base_qty, 4),
                "order_qty": round(order_qty, 4),
                "stockout_days": stockout_days,
                "note": str(cell(r, "anomaly_note") or "").strip(),
            }
        )

    inserted = 0
    updated = 0
    affected_ids: list[int] = []
    for it in accepted:
        qty = it["qty"]
        unc = cleaning.restored_demand_qty(qty, it["stockout_days"])
        quality = "断货零销量" if it["stockout_days"] >= 5 and qty == 0 else "正常"
        note = it["note"] or f"企业上传({batch_id})"
        existing = conn.execute(
            "SELECT id FROM sales_history WHERE sku_id = ? AND week_start = ? AND channel = ? AND is_duplicate = '否' ORDER BY id LIMIT 1",
            (it["sku_id"], it["week_start"], it["channel"]),
        ).fetchone()
        if existing is not None:
            rid = int(existing["id"])
            conn.execute(
                """
                UPDATE sales_history
                SET week_end = ?, sku_name = ?, category = ?, order_qty = ?, raw_qty = ?, clean_adj = 0.0,
                    actual_qty = ?, stockout_days = ?, quality_flag = ?, anomaly_note = ?,
                    uncensored_qty = ?, clean_batch_id = ?
                WHERE id = ?
                """,
                (
                    it["week_end"], it["sku_name"], it["category"], it["order_qty"], qty, qty,
                    it["stockout_days"], quality, note, unc, batch_id, rid,
                ),
            )
            updated += 1
            affected_ids.append(rid)
        else:
            cur = conn.execute(
                """
                INSERT INTO sales_history
                (week_start, week_end, sku_id, sku_name, category, channel, order_qty,
                 raw_qty, clean_adj, actual_qty, stockout_days, is_duplicate, quality_flag,
                 anomaly_note, uncensored_qty, clean_batch_id)
                VALUES (?,?,?,?,?,?,?,?,0.0,?,?, '否', ?,?,?,?)
                """,
                (
                    it["week_start"], it["week_end"], it["sku_id"], it["sku_name"], it["category"],
                    it["channel"], it["order_qty"], qty, qty, it["stockout_days"], quality, note, unc, batch_id,
                ),
            )
            rid = int(cur.lastrowid)
            inserted += 1
            affected_ids.append(rid)

    cleaning.backfill_uncensored_qty(conn, only_ids=affected_ids) if affected_ids else 0
    uncensored_written = len(affected_ids)
    if affected_ids:
        conn.execute(
            """
            INSERT INTO cleaning_logs
            (batch_id, step_name, target_obj, rule_name, row_count, before_val, after_val, adj_val, status, logged_at, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                batch_id, "上传前置清洗", filename, "Validate→Quarantine→Upsert 校验链",
                len(rows), f"原始 {len(rows)} 行",
                f"合格 {len(accepted)} 行 / 隔离 {len(quarantine_items)} 行",
                f"缺货还原落库 {uncensored_written} 行", "已处理", ts,
                f"新增 {inserted} / 幂等更新 {updated} / 隔离 {len(quarantine_items)}；原因分布 {summary}",
            ),
        )

    append_audit(
        conn,
        actor=actor,
        action_type="文件导入",
        target_obj=filename,
        before_val=f"原始 {len(rows)} 行",
        after_val=f"合格入库 {inserted + updated} 行（新增 {inserted} / 更新 {updated}），脏数据隔离 {len(quarantine_items)} 行",
        approval_status="已生效",
        notes=f"批次 {batch_id}；清洗统计 {summary}；缺货还原需求已回写 uncensored_qty",
    )
    try:
        from backend.app.services import tracing as _tracing

        result_preview = json.dumps({
            "filename": filename, "batch_id": batch_id, "total_rows": len(rows),
            "inserted": inserted, "updated": updated, "quarantined": len(quarantine_items),
            "quarantine_reasons": summary, "sample_quarantine": quarantine_items[:5],
            "columns_mapped": col_map,
        }, ensure_ascii=False, default=str)
        _tracing.record_span(
            conn,
            span_kind="data_import",
            name="表格导入校验与隔离入库",
            elapsed_ms=max(1, len(rows)),
            status="error" if (len(rows) > 0 and inserted + updated == 0 and len(quarantine_items) > 0) else "ok",
            attributes={
                "module": "data_import", "ok": True, "actor": actor, "filename": filename,
                "args": {"filename": filename, "actor": actor, "columns_mapped": col_map},
                "input": {"filename": filename, "columns": list(col_map.keys()), "total_rows": len(rows), "bytes": len(content)},
                "output": f"合格入库 {inserted + updated} 行 / 隔离 {len(quarantine_items)} 行",
                "result_preview": result_preview[:8000],
                "data_recalled": {"levels": [], "quarantine_examples": quarantine_items[:3], "summary": summary},
                "rules": [{"rule_id": "IMPORT-VALIDATE", "label": "上传前置校验规则", "detail": "SKU/日期/数值/仓码/单位/尖峰/重复 7 类校验"}],
                "citations": [{"route": "table:gov_quarantine", "label": "脏数据隔离区"}],
            },
        )
    except Exception as exc:
        _LOG.warning("import_sales_file record_span failed: %s", exc)
    if affected_ids:
        bump_write_version(conn)
    return {
        "filename": filename,
        "batch_id": batch_id,
        "total_rows": len(rows),
        "inserted_rows": inserted,
        "updated_rows": updated,
        "quarantined_rows": len(quarantine_items),
        "cleaning_summary": summary,
        "uncensored_written": uncensored_written,
        "quarantined": quarantine_items[:30],
        "columns_mapped": col_map,
        "message": f"共 {len(rows)} 行：合格入库 {inserted + updated} 行（新增 {inserted} / 幂等更新 {updated}），隔离 {len(quarantine_items)} 行已写入脏数据隔离表",
    }
