"""AI 异构数据接入 Harness：自动识别杂乱企业表格类型、语义映射字段、日度转周度、置信度例外审核与配方沉淀。"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

import openpyxl

from backend.app.core import ledger, llm_client
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import cleaning, profiles

# ============================================================================
# 统一数据中台目标表规范（Canonical Target Schemas）
# ============================================================================

CANONICAL_TABLES: dict[str, dict[str, Any]] = {
    "sales_history": {
        "label": "历史销量明细 (sales_history)",
        "required": ["sku_id", "week_start", "actual_qty"],
        "optional": ["channel", "sku_name", "stockout_days", "unit", "order_no"],
        "aliases": {
            "sku_id": ["sku_id", "sku", "sku编码", "商品编码", "货号", "品号", "物料编号", "产品编码", "item_code", "product_id"],
            "sku_name": ["sku_name", "商品名称", "品名", "产品名称", "商品", "item_name"],
            "week_start": ["week_start", "week", "周起始日", "日期", "销售日期", "出库日期", "下单日期", "单据日期", "周次", "date", "order_date"],
            "actual_qty": ["actual_qty", "销量", "实绩", "实际销量", "出库量", "发货量", "销售数量", "数量", "qty", "quantity", "sales_qty", "sales_amount", "sales"],
            "channel": ["channel", "sales_channel", "渠道", "销售渠道", "平台", "大区", "门店渠道"],
            "stockout_days": ["stockout_days", "断货天数", "缺货天数", "无货天数"],
            "unit": ["unit", "单位", "计量单位"],
            "order_no": ["order_no", "单据号", "订单号", "流水号"],
        },
    },
    "skus": {
        "label": "SKU 主数据 (skus)",
        "required": ["sku_id", "sku_name"],
        "optional": [
            "category", "main_line", "factory_code", "main_channel",
            "unit", "status", "demand_class", "shelf_life_days",
            "unit_price", "unit_cost", "gross_margin",
        ],
        "aliases": {
            "sku_id": ["sku_id", "sku", "sku编码", "商品编码", "货号", "品号", "产品编码"],
            "sku_name": ["sku_name", "商品名称", "品名", "产品名称", "名称"],
            "category": ["category", "品类", "产品品类", "大类", "类别"],
            "main_line": ["main_line", "主产线", "产线", "默认产线", "line_code"],
            "factory_code": ["factory_code", "工厂", "工厂编码", "所属工厂"],
            "main_channel": ["main_channel", "主渠道", "核心渠道", "渠道"],
            "unit": ["unit", "单位", "计量单位"],
            "status": ["status", "状态", "商品状态", "在售状态"],
            "demand_class": ["demand_class", "ABC", "XYZ", "需求分类", "分类"],
            "shelf_life_days": ["shelf_life_days", "保质期", "保质期天"],
            "unit_price": ["unit_price", "单价", "出厂价", "销售单价", "含税单价", "price"],
            "unit_cost": ["unit_cost", "成本", "单位成本", "生产成本", "标准成本", "cost"],
            "gross_margin": ["gross_margin", "毛利率", "毛利", "margin"],
        },
    },
    "finished_goods_inventory": {
        "label": "成品库存快照 (finished_goods_inventory)",
        "required": ["sku_id", "on_hand_qty"],
        "optional": ["sku_name", "safety_stock", "in_transit_qty", "warehouse"],
        "aliases": {
            "sku_id": ["sku_id", "sku", "sku编码", "商品编码", "货号", "品号"],
            "sku_name": ["sku_name", "商品名称", "品名"],
            "on_hand_qty": ["on_hand_qty", "在库库存", "现存量", "可用库存", "库存数量", "期末库存", "库存", "stock_qty"],
            "safety_stock": ["safety_stock", "安全库存", "最低库存"],
            "in_transit_qty": ["in_transit_qty", "在途库存", "在途量"],
            "warehouse": ["warehouse", "仓库", "库位"],
        },
    },
    "bom_items": {
        "label": "BOM 物料清单 (bom_items)",
        "required": ["sku_id", "material_id", "qty_per_unit"],
        "optional": ["material_name", "unit", "loss_rate"],
        "aliases": {
            "sku_id": ["sku_id", "成品编码", "父件编码", "商品编码", "sku"],
            "material_id": ["material_id", "物料编码", "子件编码", "原料编码", "料号"],
            "material_name": ["material_name", "物料名称", "子件名称", "原料名称"],
            "qty_per_unit": ["qty_per_unit", "单耗", "用量", "单位用量", "bom用量", "配比"],
            "unit": ["unit", "单位", "物料单位"],
            "loss_rate": ["loss_rate", "损耗率", "良率损耗"],
        },
    },
    "work_orders": {
        "label": "生产工单 (work_orders)",
        "required": ["mo_id", "sku_id", "plan_qty", "due_date"],
        "optional": ["line_code", "priority", "kitting_status", "sku_name"],
        "aliases": {
            "mo_id": ["mo_id", "工单号", "生产单号", "任务单号", "wo_no"],
            "sku_id": ["sku_id", "商品编码", "成品编码", "sku", "货号"],
            "sku_name": ["sku_name", "商品名称", "品名"],
            "plan_qty": ["plan_qty", "计划数量", "排产数量", "工单数量", "数量"],
            "due_date": ["due_date", "交期", "完工日期", "要求交期", "交付日期"],
            "line_code": ["line_code", "产线", "产线编码", "工作中心"],
            "priority": ["priority", "优先级", "紧急度"],
            "kitting_status": ["kitting_status", "齐套状态", "缺料状态"],
        },
    },
    "warehouse_sku_stock": {
        "label": "分仓库存快照 (warehouse_sku_stock)",
        "required": ["sku_id", "warehouse_code", "on_hand"],
        "optional": ["warehouse_name", "in_transit", "safety_stock", "min_shelf_life_days", "total_shelf_life_days"],
        "aliases": {
            "sku_id": ["sku_id", "sku", "sku编码", "商品编码", "货号", "品号", "成品编码"],
            "warehouse_code": ["warehouse_code", "仓库编码", "仓码", "库位编码", "仓库代码", "warehouse"],
            "warehouse_name": ["warehouse_name", "仓库名称", "仓库", "库位名称"],
            "on_hand": ["on_hand", "on_hand_qty", "在库库存", "在库数量", "现存量", "可用库存", "库存数量", "库存", "stock_qty", "qty", "quantity"],
            "in_transit": ["in_transit", "in_transit_qty", "在途库存", "在途数量", "在途量"],
            "safety_stock": ["safety_stock", "安全库存", "最低库存"],
            "min_shelf_life_days": ["min_shelf_life_days", "剩余保质期天", "剩余效期"],
            "total_shelf_life_days": ["total_shelf_life_days", "总保质期天", "总保质期"],
        },
    },
    "material_inventory": {
        "label": "原料库存快照 (material_inventory)",
        "required": ["material_id", "on_hand"],
        "optional": ["material_name", "unit", "safety_stock", "in_transit", "eta_date", "lead_time_days", "supplier"],
        "aliases": {
            "material_id": ["material_id", "物料编码", "原料编码", "物料编号", "料号", "item_code"],
            "material_name": ["material_name", "物料名称", "原料名称", "品名"],
            "unit": ["unit", "单位", "计量单位"],
            "on_hand": ["on_hand", "on_hand_qty", "在库库存", "原料库存", "库存数量", "现存量", "库存", "stock_qty", "qty", "quantity"],
            "safety_stock": ["safety_stock", "安全库存", "最低库存"],
            "in_transit": ["in_transit", "in_transit_qty", "在途库存", "在途量"],
            "eta_date": ["eta_date", "预计到货日期", "到货日", "到货日期", "eta"],
            "lead_time_days": ["lead_time_days", "采购提前期天", "提前期", "采购周期"],
            "supplier": ["supplier", "供应商", "供应商名称"],
        },
    },
}

ERP_CONNECTOR_SPECS: list[dict[str, Any]] = [
    {
        "connector": "SAP / 用友 / 金蝶 ERP Webhook",
        "endpoint": "POST /api/v1/ingestion/preview (multipart/form-data 或 JSON)",
        "tables": ["sales_history", "skus", "finished_goods_inventory", "warehouse_sku_stock", "material_inventory", "bom_items"],
        "auth": "API Token + 表头指纹配方自动放行",
        "status": "规范已就绪（本地上传即跑同款 Harness）",
    },
    {
        "connector": "MES 车间报工与工单同步",
        "endpoint": "POST /api/v1/ingestion/commit",
        "tables": ["work_orders", "work_order_reports"],
        "auth": "局域网内网直连 / 定时增量推送",
        "status": "规范已就绪",
    },
]


def _header_fingerprint(headers: list[str]) -> str:
    norm = sorted(re.sub(r"\s+", "", h.strip().lower()) for h in headers if h.strip())
    return hashlib.sha256("|".join(norm).encode("utf-8")).hexdigest()[:16]


def _parse_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s:
        return None
    s_clean = s.split(" ")[0].replace("/", "-").replace(".", "-")
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y-%m"):
        try:
            dt = datetime.strptime(s_clean, fmt).date()
            return dt
        except ValueError:
            continue
    return None


def _to_monday(d: date) -> str:
    return (d - timedelta(days=d.weekday())).isoformat()


def _parse_float_strict(
    val: Any,
    *,
    allow_percent: bool = False,
    percent_as_ratio: bool = True,
    allow_magnitude: bool = True,
    allow_currency: bool = True,
) -> tuple[float | None, str | None, str | None]:
    from backend.app.services.finance_math import parse_strict_number

    return parse_strict_number(
        val,
        allow_percent=allow_percent,
        percent_as_ratio=percent_as_ratio,
        allow_magnitude=allow_magnitude,
        allow_currency=allow_currency,
    )


def _parse_float(val: Any) -> float | None:
    num, err, _ = _parse_float_strict(val)
    return None if err is not None else num


def _read_tabular_bytes(filename: str, content: bytes, sheet_name: str | None = None) -> tuple[list[str], list[dict[str, Any]], list[str], str]:
    lower = filename.lower()
    if lower.endswith(".csv"):
        text = None
        for enc in ("utf-8-sig", "gb18030", "gbk", "utf-8"):
            try:
                text = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("无法识别 CSV 文件编码，请保存为 UTF-8 或 GBK 格式")
        reader = csv.DictReader(io.StringIO(text))
        headers = [str(h or "").strip() for h in (reader.fieldnames or []) if str(h or "").strip()]
        rows = [{str(k or "").strip(): v for k, v in row.items() if str(k or "").strip()} for row in reader]
        return headers, rows, ["CSV"], "CSV"

    if lower.endswith((".xlsx", ".xlsm")):
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
        sheets = list(wb.sheetnames)
        chosen = sheet_name if (sheet_name and sheet_name in sheets) else sheets[0]
        ws = wb[chosen]
        raw_rows = list(ws.iter_rows(values_only=True))
        # 自动跳过前置标题空行，定位真正表头行（至少 2 个非空单元格）
        header_idx = 0
        for idx, r in enumerate(raw_rows[:8]):
            non_empty = [c for c in r if c is not None and str(c).strip() != ""]
            if len(non_empty) >= 2:
                header_idx = idx
                break
        if not raw_rows:
            raise ValueError("工作表为空")
        headers = [str(c).strip() if c is not None else f"列{i+1}" for i, c in enumerate(raw_rows[header_idx])]
        rows = []
        for r in raw_rows[header_idx + 1 :]:
            if not any(c is not None and str(c).strip() != "" for c in r):
                continue
            rows.append({headers[i]: (r[i] if i < len(r) else None) for i in range(len(headers))})
        return headers, rows, sheets, chosen

    raise ValueError("目前仅支持 .csv / .xlsx 格式文件")


def _heuristic_match(headers: list[str], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """确定性表类型识别与列名语义匹配（同时作为 LLM 基线与离线降级引擎）。"""
    best_table = "sales_history"
    best_score = -1.0
    best_cols: list[dict[str, Any]] = []

    for tbl_name, spec in CANONICAL_TABLES.items():
        aliases: dict[str, list[str]] = spec["aliases"]
        used_targets: set[str] = set()
        col_matches: list[dict[str, Any]] = []
        req_hits = 0
        opt_hits = 0

        for h in headers:
            h_norm = re.sub(r"[\s_\-()（）]+", "", h.lower())
            matched_target = ""
            conf = 0.0
            reason = "未匹配到标准字段"

            for target, alias_list in aliases.items():
                if target in used_targets:
                    continue
                for a in alias_list:
                    a_norm = re.sub(r"[\s_\-()（）]+", "", a.lower())
                    if h_norm == a_norm:
                        matched_target = target
                        conf = 0.96
                        reason = f"表头「{h}」与标准字段 {target} 精确匹配"
                        break
                    if a_norm in h_norm or h_norm in a_norm:
                        if 0.84 > conf:
                            matched_target = target
                            conf = 0.86 if len(a_norm) >= 2 else 0.72
                            reason = f"表头「{h}」包含关键词「{a}」，推断映射为 {target}"
                if conf >= 0.95:
                    break

            # 基于样本值做兜底推断（如列值形如 SKU-1002 或 2026-12-01）
            if not matched_target and rows:
                samples = [str(r.get(h, "") or "").strip() for r in rows[:10] if r.get(h) not in (None, "")]
                if samples:
                    if all(re.match(r"^SKU[-_]?\d+", s, re.I) for s in samples[:5]) and "sku_id" not in used_targets:
                        matched_target, conf, reason = "sku_id", 0.88, "样本值全部符合 SKU 编码格式"
                    elif all(re.match(r"^M[-_]?\d+", s, re.I) for s in samples[:5]) and "material_id" in aliases and "material_id" not in used_targets:
                        matched_target, conf, reason = "material_id", 0.88, "样本值符合原料编码格式"
                    elif all(re.match(r"^MO[-_]?\d+", s, re.I) for s in samples[:5]) and "mo_id" in aliases and "mo_id" not in used_targets:
                        matched_target, conf, reason = "mo_id", 0.88, "样本值符合工单编码格式"
                    elif all(_parse_date(s) is not None for s in samples[:5]):
                        for dt_col in ("week_start", "due_date"):
                            if dt_col in aliases and dt_col not in used_targets:
                                matched_target, conf, reason = dt_col, 0.78, "样本值为日期序列（低置信度请复核）"
                                break

            if matched_target:
                used_targets.add(matched_target)
                if matched_target in spec["required"]:
                    req_hits += 1
                else:
                    opt_hits += 1
            col_matches.append({
                "source_col": h,
                "target_field": matched_target,
                "confidence": round(conf, 2),
                "reason": reason,
                "sample": str(rows[0].get(h, ""))[:32] if rows else "",
            })

        req_ratio = req_hits / max(len(spec["required"]), 1)
        score = req_ratio * 10.0 + opt_hits * 0.6
        if score > best_score:
            best_score = score
            best_table = tbl_name
            best_cols = col_matches

    # 识别时间粒度（仅销量表）
    granularity = "weekly"
    granularity_note = "按周度口径直接入库"
    date_col = next((c["source_col"] for c in best_cols if c["target_field"] == "week_start"), "")
    if best_table == "sales_history" and date_col:
        parsed_dates = sorted({d for r in rows[:200] if (d := _parse_date(r.get(date_col))) is not None})
        if len(parsed_dates) >= 3:
            diffs = [(parsed_dates[i + 1] - parsed_dates[i]).days for i in range(len(parsed_dates) - 1)]
            avg_diff = sum(diffs) / len(diffs)
            if avg_diff <= 3.5:
                granularity = "daily"
                granularity_note = f"检测到相邻日期平均间隔 {avg_diff:.1f} 天（日度明细），入库时将自动按周一聚合为周度销量"
            elif avg_diff >= 20:
                granularity = "monthly"
                granularity_note = f"检测到月度粒度（平均间隔 {avg_diff:.0f} 天），请人工确认是否拆分或按月首周入库"

    # 检测单位换算提示（例如表头写“销量(箱)”）
    unit_hint = ""
    qty_col = next((c["source_col"] for c in best_cols if c["target_field"] in ("actual_qty", "on_hand_qty", "plan_qty")), "")
    if qty_col and any(k in qty_col for k in ("箱", "吨", "千件", "万")):
        unit_hint = f"数量列「{qty_col}」包含特殊包装单位字样，如需换算为中台标准件数请填写换算系数（默认 1）"

    overall_conf = round(
        sum(c["confidence"] for c in best_cols if c["target_field"]) / max(sum(1 for c in best_cols if c["target_field"]), 1),
        2,
    )
    return {
        "detected_table": best_table,
        "confidence": overall_conf,
        "columns": best_cols,
        "granularity": granularity,
        "granularity_note": granularity_note,
        "unit_hint": unit_hint,
        "ai_rationale": f"基于表头语义与样本值分布，判定目标中台表为「{CANONICAL_TABLES[best_table]['label']}」。{granularity_note}",
    }


def _llm_refine_mapping(
    conn: sqlite3.Connection,
    headers: list[str],
    rows: list[dict[str, Any]],
    heuristic: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    """若已配置真实大模型，则由 LLM 复核并增强表结构理解与字段映射。"""
    sample_rows = [{k: str(v)[:30] for k, v in r.items()} for r in rows[:5]]
    table_catalog = {k: {"label": v["label"], "required": v["required"], "optional": v["optional"]} for k, v in CANONICAL_TABLES.items()}
    sys_prompt = (
        "你是制造业供应链数据中台的 AI 数据架构师。给定一个异构企业上传的原始表格表头与前 5 行样本，"
        "请判断它最匹配的目标中台表，并把每个原始列映射到标准字段，给出 0~1 的置信度、时间粒度(daily/weekly/monthly)与简明中文白盒解释。\n"
        "严格输出纯 JSON，不要包含 Markdown 以外的多余说明：\n"
        '{"detected_table": "sales_history|skus|finished_goods_inventory|bom_items|work_orders", '
        '"granularity": "daily|weekly|monthly", "unit_hint": "", "ai_rationale": "", '
        '"columns": [{"source_col": "", "target_field": "", "confidence": 0.95, "reason": ""}]}'
    )
    user_prompt = json.dumps(
        {"canonical_tables": table_catalog, "headers": headers, "sample_rows": sample_rows, "heuristic_hint": heuristic},
        ensure_ascii=False,
    )
    parsed, mode = llm_client.chat_json(conn, system_prompt=sys_prompt, user_prompt=user_prompt, temperature=0.05)
    if parsed and parsed.get("detected_table") in CANONICAL_TABLES and isinstance(parsed.get("columns"), list):
        # 补全样本预览字段
        by_src = {str(c.get("source_col")): c for c in parsed["columns"] if isinstance(c, dict)}
        merged_cols = []
        for h in headers:
            c = by_src.get(h, {})
            merged_cols.append({
                "source_col": h,
                "target_field": str(c.get("target_field") or ""),
                "confidence": round(float(c.get("confidence") or 0.0), 2),
                "reason": str(c.get("reason") or "AI 语义映射"),
                "sample": str(rows[0].get(h, ""))[:32] if rows else "",
            })
        return {
            "detected_table": str(parsed["detected_table"]),
            "confidence": round(
                sum(x["confidence"] for x in merged_cols if x["target_field"]) / max(sum(1 for x in merged_cols if x["target_field"]), 1),
                2,
            ),
            "columns": merged_cols,
            "granularity": str(parsed.get("granularity") or heuristic["granularity"]),
            "granularity_note": heuristic["granularity_note"],
            "unit_hint": str(parsed.get("unit_hint") or heuristic["unit_hint"]),
            "ai_rationale": str(parsed.get("ai_rationale") or heuristic["ai_rationale"]),
        }, mode
    return heuristic, "local_heuristic"


SUMMARY_ROW_RE = re.compile(r"^(?:合计|总计|小计|汇总|总汇总|grand\s*total|sub\s*total|total)[\s:：]*$", re.IGNORECASE)


def _is_summary_row(row: dict[str, Any]) -> bool:
    """自动识别企业导出表格末尾或分组的合计/小计行，避免污染数据或误报异常。"""
    for val in list(row.values())[:4]:
        s = str(val or "").strip()
        if s and SUMMARY_ROW_RE.match(s):
            return True
    return False


def _scan_row_exceptions(
    conn: sqlite3.Connection,
    table_name: str,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """试跑行级质量扫描：自动剥离合计/小计汇总行，只挑出真正异常的行供人工例外审核。"""
    mapping = {c["target_field"]: c["source_col"] for c in columns if c["target_field"]}
    known_skus = {str(r["sku_id"]) for r in conn.execute("SELECT sku_id FROM skus").fetchall()}
    exceptions: list[dict[str, Any]] = []
    counts = {
        "total_rows": len(rows),
        "clean_rows": 0,
        "anomaly_rows": 0,
        "stripped_summary_rows": 0,
        "missing_required_fields": 0,
    }

    spec = CANONICAL_TABLES[table_name]
    for req in spec["required"]:
        if req not in mapping:
            counts["missing_required_fields"] += 1

    factory_codes = {str(x["factory_code"]) for x in conn.execute("SELECT factory_code FROM factories").fetchall()}
    line_codes = {str(x["line_code"]) for x in conn.execute("SELECT line_code FROM production_lines").fetchall()}
    hist_vals: dict[str, list[float]] = {}
    if table_name == "sales_history":
        for hr in conn.execute(
            "SELECT sku_id, raw_qty FROM sales_history WHERE is_duplicate = '否' AND raw_qty IS NOT NULL AND raw_qty > 0 AND COALESCE(stockout_days,0) < 5"
        ).fetchall():
            hist_vals.setdefault(str(hr["sku_id"]), []).append(float(hr["raw_qty"]))

    seen_keys: set[tuple[str, ...]] = set()
    for idx, r in enumerate(rows, start=2):
        if _is_summary_row(r):
            counts["stripped_summary_rows"] += 1
            continue
        row_issues: list[str] = []
        sku_v = str(r.get(mapping.get("sku_id", ""), "") or "").strip().upper()
        if "sku_id" in spec["required"] and not sku_v:
            row_issues.append("缺少 SKU 编码")
        elif sku_v and table_name != "skus" and sku_v not in known_skus:
            row_issues.append(f"未知 SKU：{sku_v} 未在主数据登记（提交时自动隔离，不写入业务表）")

        if table_name == "sales_history":
            dt = _parse_date(r.get(mapping.get("week_start", "")))
            qty = _parse_float(r.get(mapping.get("actual_qty", "")))
            if dt is None:
                row_issues.append("日期格式无法解析")
            if qty is None:
                row_issues.append("销量为空（KB-002）")
            elif qty < 0:
                row_issues.append(f"销量为负值 {qty}（KB-003 拦截）")
            elif qty > 100000:
                row_issues.append(f"极端尖峰 {qty:,.0f} 箱（KB-004 拦截）")
            elif sku_v in hist_vals and len(hist_vals[sku_v]) >= 4:
                arr = hist_vals[sku_v]
                mean = sum(arr) / len(arr)
                std = (sum((x - mean) ** 2 for x in arr) / max(1, len(arr) - 1)) ** 0.5
                if qty > mean + 3.0 * std and qty > mean * 2.5:
                    row_issues.append(f"极端尖峰 {qty:,.0f} 箱超历史均值+3σ（KB-004 拦截）")
            ch = str(r.get(mapping.get("channel", ""), "默认渠道") or "默认渠道").strip()
            if sku_v and dt is not None:
                k = (sku_v, dt.isoformat(), ch, str(qty))
                if k in seen_keys:
                    row_issues.append("疑似重复单据（KB-001）")
                seen_keys.add(k)
        elif table_name == "finished_goods_inventory":
            q = _parse_float(r.get(mapping.get("on_hand_qty", "")))
            if q is None or q < 0:
                row_issues.append("在库数量无效或为负")
        elif table_name == "warehouse_sku_stock":
            q = _parse_float(r.get(mapping.get("on_hand", "")))
            if q is None or q < 0:
                row_issues.append("分仓在库数量无效或为负")
            wh = str(r.get(mapping.get("warehouse_code", ""), "") or "").strip()
            if not wh:
                row_issues.append("缺少仓库编码（无法归属库位）")
        elif table_name == "material_inventory":
            q = _parse_float(r.get(mapping.get("on_hand", "")))
            if q is None or q < 0:
                row_issues.append("原料在库数量无效或为负")
            mid = str(r.get(mapping.get("material_id", ""), "") or "").strip()
            if not mid:
                row_issues.append("缺少物料编码")
            eta_raw = r.get(mapping.get("eta_date", ""))
            if eta_raw not in (None, "") and _parse_date(eta_raw) is None:
                row_issues.append("预计到货日期格式非法")
        elif table_name == "bom_items":
            q = _parse_float(r.get(mapping.get("qty_per_unit", "")))
            if q is None or q <= 0:
                row_issues.append("BOM 单耗必须为正数")
        elif table_name == "skus":
            fac = str(r.get(mapping.get("factory_code", ""), "") or "").strip()
            if fac and factory_codes and fac not in factory_codes:
                row_issues.append(f"未知工厂编码 {fac}（可选：{', '.join(sorted(factory_codes))}）")
            ln = str(r.get(mapping.get("main_line", ""), "") or "").strip()
            if ln and line_codes and ln not in line_codes:
                row_issues.append(f"未知产线编码 {ln}（可选：{', '.join(sorted(line_codes))}）")
        elif table_name == "work_orders":
            ln = str(r.get(mapping.get("line_code", ""), "") or "").strip()
            if ln and line_codes and ln not in line_codes:
                row_issues.append(f"未知产线编码 {ln}")
            due = _parse_date(r.get(mapping.get("due_date", "")))
            if due is None:
                row_issues.append("交期日期格式非法")
            pq = _parse_float(r.get(mapping.get("plan_qty", "")))
            if pq is None or pq <= 0:
                row_issues.append("计划数量必须为正数")

        if row_issues:
            counts["anomaly_rows"] += 1
            if len(exceptions) < 25:
                exceptions.append({
                    "row_no": idx,
                    "sku_id": sku_v or "—",
                    "issues": row_issues,
                    "raw_preview": {k: str(v)[:24] for k, v in list(r.items())[:5]},
                })
        else:
            counts["clean_rows"] += 1

    return exceptions, counts


def preview_heterogeneous_file(
    conn: sqlite3.Connection,
    *,
    filename: str,
    content: bytes,
    sheet_name: str | None = None,
) -> dict[str, Any]:
    """AI 异构数据接入第 1 步：自动探测表结构、匹配企业配方、分层展示高置信自动项与低置信例外项。"""
    headers, rows, sheets, chosen_sheet = _read_tabular_bytes(filename, content, sheet_name=sheet_name)
    if not headers or not rows:
        raise ValueError("未读取到有效表头或数据行")

    fp = _header_fingerprint(headers)
    plan_id = ledger.start_run(conn, question=f"AI 异构数据接入探测：{filename} ({chosen_sheet})", context={"rows": len(rows)}, mode="ingestion_harness")

    recipe = conn.execute("SELECT * FROM ingestion_recipes WHERE header_fingerprint = ?", (fp,)).fetchone()
    recipe_id = ""
    ai_mode = "recipe_reuse"
    if recipe is not None:
        saved_map = json.loads(str(recipe["mapping_json"] or "{}"))
        cols = [
            {
                "source_col": h,
                "target_field": str(saved_map.get(h, "")),
                "confidence": 1.0 if saved_map.get(h) else 0.0,
                "reason": f"命中企业已沉淀配方「{recipe['recipe_name']}」自动映射",
                "sample": str(rows[0].get(h, ""))[:32],
            }
            for h in headers
        ]
        plan = {
            "detected_table": str(recipe["target_table"]),
            "confidence": 1.0,
            "columns": cols,
            "granularity": str(recipe["granularity"] or "weekly"),
            "granularity_note": f"沿用配方粒度：{recipe['granularity']}",
            "unit_hint": "",
            "ai_rationale": f"检测到表头指纹与企业历史配方「{recipe['recipe_name']}」完全一致（累计复用 {int(recipe['hit_count']) + 1} 次），高置信字段已自动放行。",
        }
        recipe_id = str(recipe["recipe_id"])
    else:
        heur = _heuristic_match(headers, rows)
        plan, ai_mode = _llm_refine_mapping(conn, headers, rows, heur)

    exceptions, row_stats = _scan_row_exceptions(conn, plan["detected_table"], plan["columns"], rows)
    auto_mapped = [c for c in plan["columns"] if c["target_field"] and c["confidence"] >= 0.85]
    review_columns = [c for c in plan["columns"] if not c["target_field"] or c["confidence"] < 0.85]

    job_id = f"ING-{uuid.uuid4().hex[:8].upper()}"
    # 序列化原始行（上限 2000 行防 DB 膨胀）
    serializable_rows = [
        {k: (v.isoformat() if isinstance(v, (date, datetime)) else v) for k, v in r.items()}
        for r in rows[:2000]
    ]
    conn.execute(
        """
        INSERT INTO ingestion_jobs
        (job_id, filename, sheet_name, header_fingerprint, detected_table, confidence, granularity,
         status, plan_json, raw_rows_json, exceptions_json, recipe_id, ai_mode, created_at)
        VALUES (?,?,?,?,?,?,?,'preview',?,?,?,?,?,?)
        """,
        (
            job_id, filename, chosen_sheet, fp, plan["detected_table"], plan["confidence"],
            plan["granularity"], json.dumps(plan, ensure_ascii=False),
            json.dumps(serializable_rows, ensure_ascii=False, default=str),
            json.dumps(exceptions, ensure_ascii=False), recipe_id, ai_mode, now_iso(),
        ),
    )

    ledger.record_action(
        conn, plan_id=plan_id, step_index=1, tool_name="ai_ingestion_probe",
        args={"filename": filename, "sheet": chosen_sheet, "headers": headers},
        output_summary=f"table={plan['detected_table']} conf={plan['confidence']} auto={len(auto_mapped)} review={len(review_columns)} anomalies={row_stats['anomaly_rows']}",
        status="ok",
    )
    ledger.finish_run(conn, plan_id=plan_id, status="ok", answer={"job_id": job_id, "table": plan["detected_table"]}, elapsed_ms=10)

    reconciliation = _build_reconciliation_summary(conn, plan["detected_table"], plan["columns"], rows, row_stats)
    return {
        "job_id": job_id,
        "filename": filename,
        "reconciliation_summary": reconciliation,
        "sheets": sheets,
        "sheet_name": chosen_sheet,
        "header_fingerprint": fp,
        "recipe_matched": bool(recipe_id),
        "recipe_id": recipe_id,
        "ai_mode": ai_mode,
        "detected_table": plan["detected_table"],
        "detected_table_label": CANONICAL_TABLES[plan["detected_table"]]["label"],
        "confidence": plan["confidence"],
        "granularity": plan["granularity"],
        "granularity_note": plan["granularity_note"],
        "unit_hint": plan["unit_hint"],
        "ai_rationale": plan["ai_rationale"],
        "auto_mapped": auto_mapped,
        "review_columns": review_columns,
        "all_columns": plan["columns"],
        "row_stats": row_stats,
        "exceptions": exceptions,
        "canonical_tables": {k: {"label": v["label"], "required": v["required"], "optional": v["optional"]} for k, v in CANONICAL_TABLES.items()},
    }


def commit_ingestion_job(
    conn: sqlite3.Connection,
    *,
    job_id: str,
    target_table: str | None = None,
    column_mapping: dict[str, str] | None = None,
    granularity: str | None = None,
    unit_multiplier: float = 1.0,
    skip_anomalies: bool = True,
    save_recipe: bool = True,
    recipe_name: str = "",
    actor: str = "计划员",
) -> dict[str, Any]:
    """人工确认例外项后正式写入统一数据中台（校验→隔离→幂等 Upsert→回写缺货还原→刷新画像）。"""
    from backend.app.services import importer as importer_svc

    job = conn.execute("SELECT * FROM ingestion_jobs WHERE job_id = ?", (job_id,)).fetchone()
    if job is None:
        raise ValueError(f"未找到数据接入任务：{job_id}")
    if str(job["status"]) == "committed":
        raise ValueError(f"任务 {job_id} 已提交入库，请勿重复提交")

    plan = json.loads(str(job["plan_json"] or "{}"))
    rows: list[dict[str, Any]] = json.loads(str(job["raw_rows_json"] or "[]"))
    tbl = target_table or str(job["detected_table"])
    if tbl not in CANONICAL_TABLES:
        raise ValueError(f"未知目标中台表：{tbl}")

    src_to_tgt: dict[str, str] = {}
    if column_mapping:
        src_to_tgt = {k: v for k, v in column_mapping.items() if v}
    else:
        for c in plan.get("columns", []):
            if c.get("target_field"):
                src_to_tgt[str(c["source_col"])] = str(c["target_field"])

    tgt_to_src = {v: k for k, v in src_to_tgt.items()}
    missing_req = [req for req in CANONICAL_TABLES[tbl]["required"] if req not in tgt_to_src]
    if missing_req:
        raise ValueError(f"缺少必填标准字段映射：{', '.join(missing_req)}")

    gran = granularity or str(job["granularity"] or "weekly")
    mult = float(unit_multiplier) if unit_multiplier and unit_multiplier > 0 else 1.0
    ts = now_iso()
    batch_id = f"B{ts[:10].replace('-', '')}-{uuid.uuid4().hex[:4].upper()}"
    # 入库前自动保存目标表快照，支持一键回滚
    _save_pre_commit_snapshot(conn, job_id=job_id, target_table=tbl)
    inserted = 0
    updated = 0
    stripped_summary = 0
    affected_skus: set[str] = set()
    quarantined: list[dict[str, Any]] = []
    code_counts: dict[str, int] = defaultdict(int)

    known_skus = {str(r["sku_id"]) for r in conn.execute("SELECT sku_id FROM skus").fetchall()}
    valid_factories = {str(r["factory_code"]) for r in conn.execute("SELECT factory_code FROM factories").fetchall()}
    valid_lines = {str(r["line_code"]) for r in conn.execute("SELECT line_code FROM production_lines").fetchall()}
    line_factory = {
        str(r["line_code"]): str(r["factory_code"])
        for r in conn.execute("SELECT line_code, factory_code FROM production_lines").fetchall()
    }
    default_factory = "DG" if "DG" in valid_factories else (sorted(valid_factories)[0] if valid_factories else "DG")
    spike_stats = importer_svc._sku_spike_stats(conn) if tbl == "sales_history" else {}

    data_rows: list[tuple[int, dict[str, Any]]] = []
    for idx, r in enumerate(rows, start=2):
        if _is_summary_row(r):
            stripped_summary += 1
        else:
            data_rows.append((idx, r))

    def add_quarantine(row_no: int, code: str, sku: str, reason: str, raw_row: dict[str, Any]) -> None:
        code_counts[code] += 1
        seed = repr(sorted((str(k), str(v)) for k, v in raw_row.items()))
        item_id = "Q-ING-" + hashlib.sha1(f"{job_id}|{tbl}|{row_no}|{seed}|{reason}".encode("utf-8")).hexdigest()[:12].upper()
        importer_svc.record_quarantine_row(
            conn,
            item_id=item_id,
            source_system="ERP/异构接入",
            entity=f"{job['filename']} · 第 {row_no} 行 · {sku or '未知'}",
            issue=reason,
            raw_value=seed[:400],
            expected_value=f"符合 {CANONICAL_TABLES[tbl]['label']} 字段规范；外键与主数据存在",
            note=f"接入任务 {job_id} 自动隔离（批次 {batch_id}）",
        )
        quarantined.append({"row_no": row_no, "sku_id": sku or "—", "code": code, "reason": reason, "item_id": item_id})

    if tbl == "sales_history":
        agg: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(
            lambda: {"qty": 0.0, "stockout": 0, "sku_name": "", "category": "", "rows": []}
        )
        seen_raw: set[tuple[str, str, str, float]] = set()
        seen_biz: dict[tuple[str, str, str], int] = {}
        for row_no, r in data_rows:
            sku_v = str(r.get(tgt_to_src["sku_id"], "") or "").strip().upper()
            dt = _parse_date(r.get(tgt_to_src["week_start"]))
            qty = _parse_float(r.get(tgt_to_src["actual_qty"]))
            ch = str(r.get(tgt_to_src.get("channel", ""), "默认渠道") or "默认渠道").strip()
            sk_name = str(r.get(tgt_to_src.get("sku_name", ""), "") or "").strip()
            cat_v = str(r.get(tgt_to_src.get("category", ""), "") or "").strip()
            so_days = int(_parse_float(r.get(tgt_to_src.get("stockout_days", ""))) or 0)

            if not sku_v:
                add_quarantine(row_no, "missing_field", "", "缺少 SKU 编码", r)
                continue
            if sku_v not in known_skus:
                add_quarantine(row_no, "unknown_sku", sku_v, f"未知 SKU「{sku_v}」：主数据未登记，已拦截不入历史销量", r)
                continue
            if dt is None:
                add_quarantine(row_no, "invalid_date", sku_v, f"日期格式非法「{r.get(tgt_to_src['week_start'])}」", r)
                continue
            if qty is None:
                add_quarantine(row_no, "invalid_qty", sku_v, "销量缺失或非数值", r)
                continue
            if qty < 0:
                add_quarantine(row_no, "negative_qty", sku_v, f"销量为负值 {qty:g} 箱：退货冲减须走红冲/清洗流程（KB-003）", r)
                continue
            if qty > 100000.0:
                add_quarantine(row_no, "extreme_spike", sku_v, f"极端尖峰：销量 {qty:,.0f} 箱超过单周合理上限 100,000 箱（KB-004）", r)
                continue
            if sku_v in spike_stats:
                mean_h, std_h = spike_stats[sku_v]
                upper_h = mean_h + 3.0 * std_h
                if qty > upper_h and qty > mean_h * 2.5:
                    add_quarantine(row_no, "extreme_spike", sku_v, f"极端尖峰：销量 {qty:,.0f} 箱超过历史均值+3σ 上限 {upper_h:,.0f} 箱（KB-004）", r)
                    continue
            dup_key = (sku_v, dt.isoformat(), ch, round(qty, 2))
            if skip_anomalies and dup_key in seen_raw:
                add_quarantine(row_no, "duplicate_row", sku_v, "文件内重复行（同 SKU/日期/渠道/销量，KB-001）", r)
                continue
            seen_raw.add(dup_key)
            wk = _to_monday(dt)
            if gran != "daily":
                bkey = (sku_v, wk, ch)
                if bkey in seen_biz:
                    add_quarantine(row_no, "duplicate_row", sku_v, f"文件内重复行：与第 {seen_biz[bkey]} 行同 SKU/周/渠道（KB-001）", r)
                    continue
                seen_biz[bkey] = row_no
            bucket = agg[(sku_v, wk, ch)]
            bucket["qty"] += qty * mult
            bucket["stockout"] = min(7, bucket["stockout"] + max(0, so_days))
            if sk_name:
                bucket["sku_name"] = sk_name
            if cat_v:
                bucket["category"] = cat_v
            affected_skus.add(sku_v)

        for (sku_v, wk, ch), b in agg.items():
            q_val = round(b["qty"], 1)
            if q_val > 100000.0:
                add_quarantine(0, "extreme_spike", sku_v, f"周度聚合销量 {q_val:,.0f} 箱超过单周合理上限 100,000 箱（KB-004）", {"warehouse": ch, "qty": q_val})
                continue
            if sku_v in spike_stats:
                mean_h, std_h = spike_stats.get(sku_v, (0.0, 0.0))
                upper_h = mean_h + 3.0 * std_h
                if q_val > upper_h and q_val > mean_h * 2.5:
                    add_quarantine(0, "extreme_spike", sku_v, f"周度聚合销量 {q_val:,.0f} 箱超过历史均值+3σ 上限 {upper_h:,.0f} 箱（KB-004）", {"warehouse": ch, "qty": q_val})
                    continue
            wk_end = (date.fromisoformat(wk) + timedelta(days=6)).isoformat()
            existing = conn.execute(
                "SELECT id FROM sales_history WHERE sku_id = ? AND week_start = ? AND channel = ? AND is_duplicate = '否' LIMIT 1",
                (sku_v, wk, ch),
            ).fetchone()
            unc = cleaning.restored_demand_qty(q_val, b["stockout"])
            quality = "断货零销量" if b["stockout"] >= 5 and q_val == 0 else "正常"
            if existing is not None:
                conn.execute(
                    """
                    UPDATE sales_history
                    SET order_qty = ?, raw_qty = ?, clean_adj = 0.0, actual_qty = ?,
                        stockout_days = ?, quality_flag = ?, anomaly_note = ?, uncensored_qty = ?, clean_batch_id = ?
                    WHERE id = ?
                    """,
                    (q_val, q_val, q_val, b["stockout"], quality, f"AI幂等更新({job_id}/{batch_id})", unc, batch_id, int(existing["id"])),
                )
                updated += 1
            else:
                conn.execute(
                    """
                    INSERT INTO sales_history
                    (week_start, week_end, sku_id, sku_name, category, channel,
                     order_qty, raw_qty, clean_adj, actual_qty, stockout_days, is_duplicate,
                     quality_flag, anomaly_note, uncensored_qty, clean_batch_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, '否', ?, ?, ?, ?)
                    """,
                    (
                        wk, wk_end, sku_v,
                        b["sku_name"] or sku_v,
                        b["category"] or "",
                        ch, q_val, q_val, q_val, b["stockout"], quality,
                        f"AI接入({job_id}/{batch_id})", unc, batch_id,
                    ),
                )
                inserted += 1

        cleaning.run_cleaning_pipeline(conn, batch_id)

    elif tbl == "skus":
        for row_no, r in data_rows:
            sku_v = str(r.get(tgt_to_src["sku_id"], "") or "").strip().upper()
            name_v = str(r.get(tgt_to_src["sku_name"], "") or "").strip()
            if not sku_v or not name_v:
                add_quarantine(row_no, "missing_field", sku_v, "缺少 SKU 编码或商品名称", r)
                continue
            fac = str(r.get(tgt_to_src.get("factory_code", ""), "") or "").strip() or default_factory
            if valid_factories and fac not in valid_factories:
                add_quarantine(row_no, "invalid_factory", sku_v, f"未知工厂编码 {fac}（可选：{', '.join(sorted(valid_factories))}）", r)
                continue
            line_v = str(r.get(tgt_to_src.get("main_line", ""), "") or "").strip()
            if not line_v:
                line_v = "L1" if "L1" in valid_lines else (sorted(valid_lines)[0] if valid_lines else "L1")
            if valid_lines and line_v not in valid_lines:
                add_quarantine(row_no, "invalid_line", sku_v, f"未知产线编码 {line_v}", r)
                continue
            unit_v = str(r.get(tgt_to_src.get("unit", ""), "") or "").strip()
            from backend.app.core import industry_packs as _ip_ing

            _caps_ing = _ip_ing.get_platform_capabilities(conn)
            _base_uom = str((_caps_ing.get("uom") or {}).get("base_uom") or "箱").strip() or "箱"
            if not unit_v:
                unit_v = _base_uom
            # 严禁静默把非基准单位 1:1 当成基准单位入库：若非基准单位且 sku_unit_conversions 未配换算系数则拦截进隔离池
            _valid_base_units = {_base_uom, "标准箱" if _base_uom == "箱" else _base_uom}
            if unit_v not in _valid_base_units:
                has_conv = False
                try:
                    crow = conn.execute(
                        "SELECT 1 FROM sku_unit_conversions WHERE (sku_id = ? OR sku_id = '*') AND unit_name = ? LIMIT 1",
                        (sku_v, unit_v),
                    ).fetchone()
                    has_conv = crow is not None
                except Exception:
                    has_conv = False
                if not has_conv:
                    sugg = suggest_unit_conversions_from_names([{"sku_name": name_v, "unit": unit_v}], base_uom=_base_uom)
                    sugg_hint = f"（AI 建议：{sugg[0]['notes']}）" if sugg else ""
                    add_quarantine(
                        row_no,
                        "invalid_unit",
                        sku_v,
                        f"单位「{unit_v}」缺少相对基准单位「{_base_uom}」的换算系数{sugg_hint}，严禁 1:1 入库（fix_url=/config?tab=units）",
                        {**r, "_fix_url": "/config?tab=units", "_suggested_conversion": sugg[0] if sugg else None},
                    )
                    continue
            # 严格校验 shelf_life_days（允许 NULL 与 9999，绝不默认强改 180）
            sl_raw = r.get(tgt_to_src.get("shelf_life_days", "")) if tgt_to_src.get("shelf_life_days") else None
            if sl_raw is None or str(sl_raw).strip() == "":
                sl_final: int | None = None
            else:
                sl_num, sl_err, _ = _parse_float_strict(sl_raw, allow_currency=False)
                if sl_err or sl_num is None or sl_num < 0:
                    add_quarantine(row_no, "invalid_shelf_life", sku_v, f"保质期格式非法：{sl_raw}", r)
                    continue
                sl_final = int(round(sl_num))
            # 严格校验并导入单价、成本与毛利率（允许真实负毛利，绝不捏造 ¥45/36%）
            up_val, up_err, _ = _parse_float_strict(r.get(tgt_to_src.get("unit_price", "")), allow_currency=True)
            uc_val, uc_err, _ = _parse_float_strict(r.get(tgt_to_src.get("unit_cost", "")), allow_currency=True)
            gm_val, gm_err, _ = _parse_float_strict(
                r.get(tgt_to_src.get("gross_margin", "")),
                allow_percent=True,
                percent_as_ratio=True,
                allow_currency=False,
            )
            if up_err or uc_err or gm_err:
                add_quarantine(row_no, "invalid_finance", sku_v, up_err or uc_err or gm_err or "财务字段格式非法", r)
                continue
            if (up_val is not None and up_val < 0) or (uc_val is not None and uc_val < 0):
                add_quarantine(row_no, "invalid_finance", sku_v, "单价或单位成本不能为负数", r)
                continue
            up_final = round(up_val, 4) if up_val is not None else 0.0
            uc_final = round(uc_val, 4) if uc_val is not None else 0.0
            if gm_val is not None and abs(gm_val) > 1.5:
                gm_val = gm_val / 100.0
            if up_final > 0 and uc_final > 0:
                # 单价与成本俱在时，强制按 (单价 - 成本) / 单价 同步重算毛利率（保留真实负毛利）
                gm_final = round((up_final - uc_final) / up_final, 4)
            elif gm_val is not None:
                gm_final = round(gm_val, 4)
            else:
                gm_final = 0.0

            existed = conn.execute("SELECT 1 FROM skus WHERE sku_id = ?", (sku_v,)).fetchone()
            conn.execute(
                """
                INSERT INTO skus (sku_id, sku_name, category, main_line, factory_code, main_channel, unit, shelf_life_days, status, demand_class, unit_price, unit_cost, gross_margin)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(sku_id) DO UPDATE SET
                    sku_name = excluded.sku_name,
                    category = COALESCE(NULLIF(excluded.category, ''), skus.category),
                    main_line = COALESCE(NULLIF(excluded.main_line, ''), skus.main_line),
                    factory_code = excluded.factory_code,
                    main_channel = COALESCE(NULLIF(excluded.main_channel, ''), skus.main_channel),
                    unit = excluded.unit,
                    shelf_life_days = excluded.shelf_life_days,
                    status = COALESCE(NULLIF(excluded.status, ''), skus.status),
                    unit_price = CASE WHEN excluded.unit_price > 0 THEN excluded.unit_price ELSE skus.unit_price END,
                    unit_cost = CASE WHEN excluded.unit_cost > 0 THEN excluded.unit_cost ELSE skus.unit_cost END,
                    gross_margin = CASE
                        WHEN excluded.unit_price > 0 AND excluded.unit_cost > 0 THEN excluded.gross_margin
                        WHEN excluded.gross_margin != 0 THEN excluded.gross_margin
                        ELSE skus.gross_margin
                    END
                """,
                (
                    sku_v, name_v,
                    str(r.get(tgt_to_src.get("category", ""), "通用") or "通用").strip(),
                    line_v, fac,
                    str(r.get(tgt_to_src.get("main_channel", ""), "") or "").strip(),
                    unit_v,
                    sl_final,
                    str(r.get(tgt_to_src.get("status", ""), "在售") or "在售").strip(),
                    str(r.get(tgt_to_src.get("demand_class", ""), "B-Y") or "B-Y").strip(),
                    up_final, uc_final, gm_final,
                ),
            )
            if existed:
                updated += 1
            else:
                inserted += 1
            affected_skus.add(sku_v)

    elif tbl == "finished_goods_inventory":
        for row_no, r in data_rows:
            sku_v = str(r.get(tgt_to_src["sku_id"], "") or "").strip().upper()
            qty, q_err, _ = _parse_float_strict(r.get(tgt_to_src["on_hand_qty"]))
            if not sku_v or sku_v not in known_skus:
                add_quarantine(row_no, "unknown_sku", sku_v, f"未知 SKU「{sku_v}」：成品库存禁止写入未登记商品", r)
                continue
            if q_err or qty is None or qty < 0:
                add_quarantine(row_no, "invalid_qty", sku_v, q_err or "在库数量无效或为负", r)
                continue
            safety = _parse_float(r.get(tgt_to_src.get("safety_stock", ""))) or 0.0
            in_tr = _parse_float(r.get(tgt_to_src.get("in_transit_qty", ""))) or 0.0
            # 按真实历史销量推导周均需求与周转状态，严禁硬编码 avg_wk_demand=1000 与 status='充足'
            drow = conn.execute(
                "SELECT AVG(wk_qty) AS avg_d FROM (SELECT week_start, SUM(actual_qty) AS wk_qty FROM sales_history WHERE sku_id = ? GROUP BY week_start ORDER BY week_start DESC LIMIT 8)",
                (sku_v,),
            ).fetchone()
            real_avg_d = round(float(drow["avg_d"] or 0.0), 1) if drow is not None else 0.0
            oh_final = round(qty * mult, 1)
            it_final = round(in_tr * mult, 1)
            sf_final = round(safety * mult, 1)
            cov_wks = round(oh_final / real_avg_d, 2) if real_avg_d > 0 else 0.0
            if real_avg_d <= 0:
                inv_status = "待补销量"
            elif sf_final > 0 and oh_final < sf_final:
                inv_status = "偏低预警"
            elif cov_wks < 1.5:
                inv_status = "缺货风险"
            else:
                inv_status = "健康"
            srow = conn.execute("SELECT sku_name FROM skus WHERE sku_id = ?", (sku_v,)).fetchone()
            sname = str(srow["sku_name"]) if srow is not None else sku_v
            existed = conn.execute("SELECT 1 FROM finished_goods_inventory WHERE sku_id = ?", (sku_v,)).fetchone()
            conn.execute(
                """
                INSERT INTO finished_goods_inventory (sku_id, sku_name, on_hand, in_transit, safety_stock, avg_wk_demand, coverage_weeks, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sku_id) DO UPDATE SET
                    on_hand = excluded.on_hand,
                    in_transit = excluded.in_transit,
                    safety_stock = CASE WHEN excluded.safety_stock > 0 THEN excluded.safety_stock ELSE finished_goods_inventory.safety_stock END,
                    avg_wk_demand = CASE WHEN excluded.avg_wk_demand > 0 THEN excluded.avg_wk_demand ELSE finished_goods_inventory.avg_wk_demand END,
                    coverage_weeks = CASE WHEN excluded.avg_wk_demand > 0 THEN excluded.coverage_weeks ELSE finished_goods_inventory.coverage_weeks END,
                    status = excluded.status
                """,
                (sku_v, sname, oh_final, it_final, sf_final, real_avg_d, cov_wks, inv_status),
            )
            if existed:
                updated += 1
            else:
                inserted += 1
            affected_skus.add(sku_v)

    elif tbl == "warehouse_sku_stock":
        for row_no, r in data_rows:
            sku_v = str(r.get(tgt_to_src["sku_id"], "") or "").strip().upper()
            wh_v = str(r.get(tgt_to_src["warehouse_code"], "") or "").strip().upper()
            qty = _parse_float(r.get(tgt_to_src["on_hand"]))
            if not sku_v or sku_v not in known_skus:
                add_quarantine(row_no, "unknown_sku", sku_v, f"未知 SKU「{sku_v}」：分仓库存禁止写入未登记商品", r)
                continue
            if not wh_v:
                add_quarantine(row_no, "missing_field", sku_v, "缺少仓库编码（无法归属库位）", r)
                continue
            if qty is None or qty < 0:
                add_quarantine(row_no, "invalid_qty", sku_v, "分仓在库数量无效或为负", r)
                continue
            in_tr = max(0.0, _parse_float(r.get(tgt_to_src.get("in_transit", ""))) or 0.0)
            safety = max(0.0, _parse_float(r.get(tgt_to_src.get("safety_stock", ""))) or 0.0)
            raw_min_sl = _parse_float(r.get(tgt_to_src.get("min_shelf_life_days", "")))
            raw_tot_sl = _parse_float(r.get(tgt_to_src.get("total_shelf_life_days", "")))
            # 未填保质期时记为 0（未维护效期），严禁静默捏造 90/180 天长保掩盖短保风险
            min_sl = int(raw_min_sl) if raw_min_sl is not None else 0
            tot_sl = int(raw_tot_sl) if raw_tot_sl is not None else 0
            if min_sl < 0 or tot_sl < 0 or (tot_sl > 0 and min_sl > tot_sl):
                add_quarantine(row_no, "invalid_date", sku_v, "保质期天数关系非法（剩余效期须在 0~总保质期之间）", r)
                continue
            drow = conn.execute(
                "SELECT AVG(wk_qty) AS avg_d FROM (SELECT week_start, SUM(actual_qty) AS wk_qty FROM sales_history WHERE sku_id = ? GROUP BY week_start ORDER BY week_start DESC LIMIT 8)",
                (sku_v,),
            ).fetchone()
            real_avg_d = round(float(drow["avg_d"] or 0.0), 1) if drow is not None else 0.0
            existed = conn.execute(
                "SELECT 1 FROM warehouse_sku_stock WHERE warehouse_code = ? AND sku_id = ?", (wh_v, sku_v)
            ).fetchone()
            conn.execute(
                """
                INSERT INTO warehouse_sku_stock
                (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(warehouse_code, sku_id) DO UPDATE SET
                    on_hand = excluded.on_hand,
                    in_transit = excluded.in_transit,
                    safety_stock = excluded.safety_stock,
                    avg_wk_demand = CASE WHEN excluded.avg_wk_demand > 0 THEN excluded.avg_wk_demand ELSE warehouse_sku_stock.avg_wk_demand END,
                    min_shelf_life_days = CASE WHEN excluded.min_shelf_life_days > 0 THEN excluded.min_shelf_life_days ELSE warehouse_sku_stock.min_shelf_life_days END,
                    total_shelf_life_days = CASE WHEN excluded.total_shelf_life_days > 0 THEN excluded.total_shelf_life_days ELSE warehouse_sku_stock.total_shelf_life_days END
                """,
                (wh_v, sku_v, round(qty * mult, 1), round(in_tr * mult, 1), round(safety * mult, 1), real_avg_d, min_sl, tot_sl),
            )
            if existed:
                updated += 1
            else:
                inserted += 1
            affected_skus.add(sku_v)

    elif tbl == "material_inventory":
        for row_no, r in data_rows:
            mid = str(r.get(tgt_to_src["material_id"], "") or "").strip().upper()
            qty = _parse_float(r.get(tgt_to_src["on_hand"]))
            if not mid:
                add_quarantine(row_no, "missing_field", "", "缺少物料编码", r)
                continue
            if qty is None or qty < 0:
                add_quarantine(row_no, "invalid_qty", mid, "原料在库数量无效或为负", r)
                continue
            mname = str(r.get(tgt_to_src.get("material_name", ""), "") or mid).strip()
            unit_v = str(r.get(tgt_to_src.get("unit", ""), "") or "kg").strip()
            safety = max(0.0, _parse_float(r.get(tgt_to_src.get("safety_stock", ""))) or 0.0)
            in_tr = max(0.0, _parse_float(r.get(tgt_to_src.get("in_transit", ""))) or 0.0)
            eta_raw = r.get(tgt_to_src.get("eta_date", ""))
            if eta_raw not in (None, ""):
                eta_dt = _parse_date(eta_raw)
                if eta_dt is None:
                    add_quarantine(row_no, "invalid_date", mid, f"预计到货日期格式非法「{eta_raw}」", r)
                    continue
                eta_s = eta_dt.isoformat()
            else:
                eta_s = ""
            lead_days = max(0, int(_parse_float(r.get(tgt_to_src.get("lead_time_days", ""))) or 7))
            supplier = str(r.get(tgt_to_src.get("supplier", ""), "") or "").strip()
            existed = conn.execute("SELECT 1 FROM material_inventory WHERE material_id = ?", (mid,)).fetchone()
            conn.execute(
                """
                INSERT INTO material_inventory
                (material_id, material_name, material_type, unit, on_hand, safety_stock, in_transit, eta_date, lead_time_days, supplier, status)
                VALUES (?,?, '原料', ?, ?, ?, ?, ?, ?, ?, '充足')
                ON CONFLICT(material_id) DO UPDATE SET
                    material_name = excluded.material_name,
                    unit = excluded.unit,
                    on_hand = excluded.on_hand,
                    safety_stock = excluded.safety_stock,
                    in_transit = excluded.in_transit,
                    eta_date = excluded.eta_date,
                    lead_time_days = excluded.lead_time_days,
                    supplier = excluded.supplier
                """,
                (mid, mname, unit_v, round(qty * mult, 1), round(safety * mult, 1), round(in_tr * mult, 1), eta_s, lead_days, supplier),
            )
            conn.execute(
                """
                INSERT INTO materials (material_id, material_name, unit, supplier, lead_time_days, safety_stock)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(material_id) DO UPDATE SET
                    material_name = excluded.material_name, unit = excluded.unit,
                    supplier = COALESCE(NULLIF(excluded.supplier, ''), materials.supplier),
                    lead_time_days = excluded.lead_time_days,
                    safety_stock = excluded.safety_stock
                """,
                (mid, mname, unit_v, supplier, lead_days, round(safety * mult, 1)),
            )
            if existed:
                updated += 1
            else:
                inserted += 1

    elif tbl == "bom_items":
        for row_no, r in data_rows:
            sku_v = str(r.get(tgt_to_src["sku_id"], "") or "").strip().upper()
            mat_v = str(r.get(tgt_to_src["material_id"], "") or "").strip().upper()
            q = _parse_float(r.get(tgt_to_src["qty_per_unit"]))
            if not sku_v or sku_v not in known_skus:
                add_quarantine(row_no, "unknown_sku", sku_v, f"未知 SKU「{sku_v}」：BOM 禁止挂接到未登记商品", r)
                continue
            if not mat_v:
                add_quarantine(row_no, "missing_field", sku_v, "缺少物料编码", r)
                continue
            if q is None or q <= 0:
                add_quarantine(row_no, "invalid_qty", sku_v, "BOM 单耗必须为正数", r)
                continue
            mname = str(r.get(tgt_to_src.get("material_name", ""), mat_v) or mat_v).strip()
            unit_v = str(r.get(tgt_to_src.get("unit", ""), "kg") or "kg").strip()
            conn.execute("INSERT OR IGNORE INTO materials (material_id, material_name, unit, supplier, lead_time_days) VALUES (?,?,?,'待补全',7)", (mat_v, mname, unit_v))
            existed = conn.execute("SELECT 1 FROM bom_items WHERE sku_id = ? AND material_id = ?", (sku_v, mat_v)).fetchone()
            conn.execute(
                """
                INSERT INTO bom_items (sku_id, sku_name, material_id, material_name, unit, usage_per_unit)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(sku_id, material_id) DO UPDATE SET
                    sku_name=excluded.sku_name, material_name=excluded.material_name,
                    unit=excluded.unit, usage_per_unit=excluded.usage_per_unit
                """,
                (sku_v, sku_v, mat_v, mname, unit_v, round(q * mult, 4)),
            )
            if existed:
                updated += 1
            else:
                inserted += 1
            affected_skus.add(sku_v)

    elif tbl == "work_orders":
        for row_no, r in data_rows:
            mo_v = str(r.get(tgt_to_src["mo_id"], "") or "").strip()
            sku_v = str(r.get(tgt_to_src["sku_id"], "") or "").strip().upper()
            qty = _parse_float(r.get(tgt_to_src["plan_qty"]))
            due = _parse_date(r.get(tgt_to_src["due_date"]))
            if not mo_v or not sku_v:
                add_quarantine(row_no, "missing_field", sku_v, "缺少工单号或 SKU 编码", r)
                continue
            if sku_v not in known_skus:
                add_quarantine(row_no, "unknown_sku", sku_v, f"未知 SKU「{sku_v}」：工单禁止写入未登记商品", r)
                continue
            if qty is None or qty <= 0 or due is None:
                add_quarantine(row_no, "invalid_qty", sku_v, "计划数量必须为正数且交期日期合法", r)
                continue
            line_c = str(r.get(tgt_to_src.get("line_code", ""), "") or "L1").strip()
            if valid_lines and line_c not in valid_lines:
                add_quarantine(row_no, "invalid_line", sku_v, f"未知产线编码 {line_c}", r)
                continue
            prio = str(r.get(tgt_to_src.get("priority", ""), "中") or "中").strip()
            kit = str(r.get(tgt_to_src.get("kitting_status", ""), "齐套") or "齐套").strip()
            fac = line_factory.get(line_c, default_factory)
            existed = conn.execute("SELECT 1 FROM work_orders WHERE mo_id = ?", (mo_v,)).fetchone()
            conn.execute(
                """
                INSERT INTO work_orders
                (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours, due_date, priority, kitting_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mo_id) DO UPDATE SET
                    sku_id=excluded.sku_id, sku_name=excluded.sku_name,
                    line_code=excluded.line_code, line_name=excluded.line_name,
                    factory_code=excluded.factory_code,
                    plan_qty=excluded.plan_qty, plan_hours=excluded.plan_hours,
                    due_date=excluded.due_date, priority=excluded.priority, kitting_status=excluded.kitting_status
                """,
                (
                    mo_v, sku_v, sku_v, line_c, line_c, fac,
                    round(qty * mult, 1),
                    round((qty * mult) / _resolve_line_net_rate(conn, line_c), 2),
                    due.isoformat(), prio, kit,
                ),
            )
            if existed:
                updated += 1
            else:
                inserted += 1
            affected_skus.add(sku_v)

    # 沉淀企业接入配方（下次同表头指纹自动命中）
    saved_recipe_id = str(job["recipe_id"] or "")
    if save_recipe:
        fp = str(job["header_fingerprint"])
        existing_r = conn.execute("SELECT recipe_id, hit_count FROM ingestion_recipes WHERE header_fingerprint = ?", (fp,)).fetchone()
        if existing_r:
            saved_recipe_id = str(existing_r["recipe_id"])
            conn.execute(
                "UPDATE ingestion_recipes SET mapping_json=?, granularity=?, target_table=?, hit_count=hit_count+1, updated_at=? WHERE recipe_id=?",
                (json.dumps(src_to_tgt, ensure_ascii=False), gran, tbl, ts, saved_recipe_id),
            )
        else:
            saved_recipe_id = f"RCP-{uuid.uuid4().hex[:6].upper()}"
            rname = recipe_name.strip() or f"{job['filename']} → {CANONICAL_TABLES[tbl]['label']}"
            conn.execute(
                """
                INSERT INTO ingestion_recipes
                (recipe_id, recipe_name, header_fingerprint, target_table, mapping_json, granularity, unit_rules_json, created_by, hit_count, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,1,?,?)
                """,
                (saved_recipe_id, rname, fp, tbl, json.dumps(src_to_tgt, ensure_ascii=False), gran, json.dumps({"multiplier": mult}), actor, ts, ts),
            )

    conn.execute(
        "UPDATE ingestion_jobs SET status='committed', detected_table=?, granularity=?, recipe_id=?, committed_at=? WHERE job_id=?",
        (tbl, gran, saved_recipe_id, ts, job_id),
    )
    conn.execute(
        "INSERT INTO pipeline_batches (batch_id, batch_type, started_at, ended_at, duration, status, input_desc, output_desc, anomaly_cnt, notes) "
        "VALUES (?,'AI异构接入',?,?,'1s','成功',?,?,?,?)",
        (batch_id, ts, ts, f"{job['filename']} ({len(rows)}行)", f"{tbl} 写入 {inserted} 条 / 更新 {updated} 条", len(quarantined), f"配方 {saved_recipe_id or '无'}"),
    )
    append_audit(
        conn, actor=actor, action_type="AI异构数据入库", target_obj=f"{job['filename']} → {tbl}",
        before_val=f"原始 {len(rows)} 行 ({gran})",
        after_val=f"新增 {inserted} 条 / 更新 {updated} 条 / 隔离 {len(quarantined)} 条",
        approval_status="已生效", notes=f"任务 {job_id}，沉淀配方 {saved_recipe_id}；校验分布 {dict(code_counts)}",
    )

    if tbl in ("work_orders", "skus", "finished_goods_inventory", "warehouse_sku_stock", "material_inventory", "bom_items") and (inserted + updated) > 0:
        conn.execute("DELETE FROM active_aps_meta")
        conn.execute("DELETE FROM active_aps_schedule")

    # 回写缺货还原需求值（非销售表导入也确保全表无空值）
    if tbl != "sales_history":
        cleaning.backfill_uncensored_qty(conn)

    prof_res = profiles.generate_profiles_for_batch(conn, batch_id, generated_by=f"ingestion-trigger:{job['ai_mode']}")

    return {
        "job_id": job_id,
        "batch_id": batch_id,
        "target_table": tbl,
        "granularity": gran,
        "inserted_rows": inserted,
        "updated_rows": updated,
        "skipped_rows": len(quarantined),
        "quarantined_rows": len(quarantined),
        "quarantined": quarantined[:30],
        "validation_summary": dict(code_counts),
        "stripped_summary_rows": stripped_summary,
        "affected_skus": sorted(affected_skus),
        "saved_recipe_id": saved_recipe_id,
        "refreshed_profiles": prof_res["generated_profiles"],
    }


def get_data_readiness(conn: sqlite3.Connection) -> dict[str, Any]:
    """数据中台完备度体检：评估 6 大业务表是否就绪、已解锁哪些模块与缺失项的接入指引。"""
    checks = [
        ("skus", "SKU 主数据", "SELECT COUNT(*) c FROM skus", 1, "预测/画像/排产公共底座"),
        ("sales_history", "历史销量明细", "SELECT COUNT(*) c FROM sales_history WHERE is_duplicate='否'", 12, "需求预测、因子筛选与回测 WAPE"),
        ("line_weekly_calendar", "产线与周产能日历", "SELECT COUNT(*) c FROM line_weekly_calendar", 4, "S&OP 产销平衡与瓶颈识别"),
        ("finished_goods_inventory", "成品库存快照", "SELECT COUNT(*) c FROM finished_goods_inventory", 1, "库存覆盖天数与 MPS 净需求补产"),
        ("bom_items", "BOM 与物料库存", "SELECT COUNT(*) c FROM bom_items", 1, "BOM 展开、齐套校验与 KB-010 拦截"),
        ("work_orders", "生产工单", "SELECT COUNT(*) c FROM work_orders", 1, "APS 有限产能甘特图排产与急单插单"),
    ]
    items: list[dict[str, Any]] = []
    ready_cnt = 0
    missing_hints: list[str] = []
    for table_key, label, sql, min_rows, unlocks in checks:
        cnt = int(conn.execute(sql).fetchone()["c"])
        if cnt >= min_rows:
            status = "就绪"
            ready_cnt += 1
        elif cnt > 0:
            status = "偏少"
            missing_hints.append(f"建议补充「{label}」（当前 {cnt} 条，建议 ≥{min_rows} 条）以提升 {unlocks} 精度")
        else:
            status = "缺失"
            missing_hints.append(f"缺少「{label}」，上传后即可解锁：{unlocks}")
        items.append({
            "table_key": table_key,
            "label": label,
            "row_count": cnt,
            "min_recommended": min_rows,
            "status": status,
            "unlocks": unlocks,
        })

    # 额外检查是否存在“有销量但无产线日历”的孤儿 SKU
    orphan_skus = int(
        conn.execute(
            "SELECT COUNT(*) c FROM skus s WHERE s.status != '停产' AND NOT EXISTS (SELECT 1 FROM production_lines l WHERE l.line_code = s.main_line)"
        ).fetchone()["c"]
    )
    if orphan_skus > 0:
        missing_hints.append(f"检测到 {orphan_skus} 个在售 SKU 绑定的主产线不存在于产线主数据，请核对产线映射")

    score_pct = round((ready_cnt / len(checks)) * 100.0, 0)
    return {
        "score_pct": score_pct,
        "ready_count": ready_cnt,
        "total_domains": len(checks),
        "orphan_skus": orphan_skus,
        "items": items,
        "advice": missing_hints[0] if missing_hints else "六大中台数据域已全部就绪，可运行全链路预测、S&OP、MPS 与 APS 排产。",
        "missing_hints": missing_hints,
    }


def list_recipes_and_jobs(conn: sqlite3.Connection) -> dict[str, Any]:
    recipes = [dict(r) for r in conn.execute("SELECT * FROM ingestion_recipes ORDER BY updated_at DESC LIMIT 30").fetchall()]
    for r in recipes:
        r["mapping"] = json.loads(str(r.pop("mapping_json", "{}")))
    jobs = [
        dict(r)
        for r in conn.execute(
            "SELECT job_id, filename, sheet_name, detected_table, confidence, granularity, status, recipe_id, ai_mode, created_at, committed_at "
            "FROM ingestion_jobs ORDER BY created_at DESC LIMIT 20"
        ).fetchall()
    ]
    return {
        "recipes": recipes,
        "jobs": jobs,
        "connector_specs": ERP_CONNECTOR_SPECS,
        "readiness": get_data_readiness(conn),
        "lines": _data_freshness_lines(conn),
    }


def _data_freshness_lines(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """三条数据线的真实同步状态：上次同步时间、状态徽章与记录数（全部读库，不写死文案）。"""
    lines: list[dict[str, Any]] = []

    def _last_job(tables: tuple[str, ...]) -> dict[str, Any] | None:
        try:
            placeholders = ",".join("?" for _ in tables)
            row = conn.execute(
                f"""
                SELECT job_id, filename, status, created_at, committed_at
                FROM ingestion_jobs
                WHERE detected_table IN ({placeholders})
                ORDER BY COALESCE(NULLIF(committed_at, ''), created_at) DESC
                LIMIT 1
                """,
                tables,
            ).fetchone()
            return dict(row) if row else None
        except Exception:
            return None

    # 1) WMS 库存：成品 + 原料快照条数与最近一次库存类接入任务
    try:
        fg_cnt = int(conn.execute("SELECT COUNT(*) c FROM finished_goods_inventory").fetchone()["c"])
        mat_cnt = int(conn.execute("SELECT COUNT(*) c FROM material_inventory").fetchone()["c"])
    except Exception:
        fg_cnt = mat_cnt = 0
    inv_job = _last_job(("finished_goods_inventory", "material_inventory"))
    inv_sync = str((inv_job or {}).get("committed_at") or (inv_job or {}).get("created_at") or "")
    lines.append(
        {
            "key": "wms_inventory",
            "label": "WMS 成品 / 原料库存",
            "status": "就绪" if fg_cnt > 0 and mat_cnt > 0 else "待补数",
            "last_sync": inv_sync,
            "records": fg_cnt + mat_cnt,
            "unit": "条快照",
            "source": f"成品 {fg_cnt} · 原料 {mat_cnt}",
            "note": "库存只读，排产与齐套均基于该快照计算",
        }
    )

    # 2) ERP 订单：历史销量明细条数与销量类接入任务
    try:
        sales_cnt = int(conn.execute("SELECT COUNT(*) c FROM sales_history WHERE is_duplicate = '否'").fetchone()["c"])
    except Exception:
        sales_cnt = 0
    sales_job = _last_job(("sales_history",))
    lines.append(
        {
            "key": "erp_orders",
            "label": "ERP 销售订单与交期",
            "status": "就绪" if sales_cnt > 0 else "待补数",
            "last_sync": str((sales_job or {}).get("committed_at") or (sales_job or {}).get("created_at") or ""),
            "records": sales_cnt,
            "unit": "条销量周",
            "source": str((sales_job or {}).get("filename") or "初始快照"),
            "note": "新订单只进待评审池，不自动改已发布排程",
        }
    )

    # 3) 需求预测：当前执行版本的发布时间与预测行数
    ent = conn.execute("SELECT active_version FROM enterprise_config WHERE id = 1").fetchone()
    active_ver = str(ent["active_version"] or "") if ent else ""
    fv = None
    if active_ver:
        try:
            fv = conn.execute(
                "SELECT version, published_at, event_count FROM forecast_versions WHERE version = ?",
                (active_ver,),
            ).fetchone()
        except Exception:
            fv = None
    fc_cnt = 0
    if active_ver:
        try:
            fc_cnt = int(
                conn.execute("SELECT COUNT(*) c FROM forecast_baseline WHERE version = ?", (active_ver,)).fetchone()["c"]
            )
        except Exception:
            fc_cnt = 0
    lines.append(
        {
            "key": "demand_forecast",
            "label": "需求预测版本",
            "status": "就绪" if fc_cnt > 0 else "待补数",
            "last_sync": str((fv["published_at"] if fv else "") or ""),
            "records": fc_cnt,
            "unit": "条周预测",
            "source": f"版本 {active_ver or '—'} · 已采纳事件 {int((fv['event_count'] if fv else 0) or 0)} 条",
            "note": "每周定时重算，也可在下方立即重算一版",
        }
    )
    return lines


# ============================================================================
# v12.4 入库前财务与数量对账门禁 + 自动快照一键回滚
# ============================================================================

_ROLLBACK_ALLOWED_TABLES = {
    "sales_history",
    "skus",
    "finished_goods_inventory",
    "warehouse_sku_stock",
    "material_inventory",
    "bom_items",
    "work_orders",
}


def _resolve_line_net_rate(conn: sqlite3.Connection, line_code: str) -> float:
    """按产线主数据真实净节拍（std_rate * eff_ratio）核算工单工时，无配置时回退 100 箱/h。"""
    try:
        row = conn.execute(
            "SELECT std_rate, eff_ratio FROM production_lines WHERE line_code = ?",
            (line_code,),
        ).fetchone()
        if row is not None:
            rate = float(row["std_rate"] or 0.0) * float(row["eff_ratio"] or 1.0)
            if rate > 0:
                return rate
    except Exception:
        pass
    return 100.0


def _ensure_rollback_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ingestion_rollback_snapshots (
            job_id TEXT PRIMARY KEY,
            target_table TEXT NOT NULL,
            row_count INTEGER NOT NULL DEFAULT 0,
            snapshot_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            rolled_back_at TEXT DEFAULT ''
        )
        """
    )


def _save_pre_commit_snapshot(conn: sqlite3.Connection, *, job_id: str, target_table: str) -> None:
    if target_table not in _ROLLBACK_ALLOWED_TABLES:
        return
    from backend.app.services.finance_math import beijing_now_str

    _ensure_rollback_table(conn)
    rows = [dict(r) for r in conn.execute(f"SELECT * FROM {target_table}").fetchall()]
    conn.execute(
        """
        INSERT INTO ingestion_rollback_snapshots
        (job_id, target_table, row_count, snapshot_json, created_at, rolled_back_at)
        VALUES (?, ?, ?, ?, ?, '')
        ON CONFLICT(job_id) DO UPDATE SET
            target_table=excluded.target_table, row_count=excluded.row_count,
            snapshot_json=excluded.snapshot_json, created_at=excluded.created_at,
            rolled_back_at=excluded.rolled_back_at
        """,
        (job_id, target_table, len(rows), json.dumps(rows, ensure_ascii=False, default=str), beijing_now_str()),
    )


def rollback_ingestion_job(conn: sqlite3.Connection, *, job_id: str, actor: str = "管理员") -> dict[str, Any]:
    """将指定已提交导入任务一键回滚至入库前快照，保障错账可逆。"""
    from backend.app.services.finance_math import beijing_now_str

    _ensure_rollback_table(conn)
    snap = conn.execute(
        "SELECT job_id, target_table, row_count, snapshot_json, rolled_back_at FROM ingestion_rollback_snapshots WHERE job_id = ?",
        (job_id,),
    ).fetchone()
    if snap is None:
        raise ValueError(f"未找到任务 {job_id} 的入库前快照，无法回滚")
    if str(snap["rolled_back_at"] or "").strip():
        return {
            "rolled_back": True,
            "already_rolled_back": True,
            "job_id": job_id,
            "target_table": str(snap["target_table"]),
            "restored_rows": int(snap["row_count"] or 0),
        }

    tbl = str(snap["target_table"])
    if tbl not in _ROLLBACK_ALLOWED_TABLES:
        raise ValueError(f"目标表 {tbl} 不支持自动回滚")

    saved_rows: list[dict[str, Any]] = json.loads(str(snap["snapshot_json"] or "[]"))
    conn.execute(f"DELETE FROM {tbl}")
    if saved_rows:
        cols = list(saved_rows[0].keys())
        col_sql = ", ".join(cols)
        ph_sql = ", ".join("?" for _ in cols)
        for row in saved_rows:
            conn.execute(
                f"INSERT INTO {tbl} ({col_sql}) VALUES ({ph_sql})",
                [row.get(c) for c in cols],
            )
    ts = beijing_now_str()
    conn.execute(
        "UPDATE ingestion_rollback_snapshots SET rolled_back_at = ? WHERE job_id = ?",
        (ts, job_id),
    )
    conn.execute(
        "UPDATE ingestion_jobs SET status = 'rolled_back' WHERE job_id = ?",
        (job_id,),
    )
    append_audit(
        conn,
        actor=actor or "管理员",
        action_type="数据导入一键回滚",
        target_obj=f"{job_id} → {tbl}",
        before_val=f"已提交入库 ({tbl})",
        after_val=f"已回滚恢复 {len(saved_rows)} 行",
        approval_status="已生效",
        notes=f"一键回滚导入任务 {job_id}（恢复表 {tbl} 共 {len(saved_rows)} 行，时间 {ts}）",
    )
    return {
        "rolled_back": True,
        "already_rolled_back": False,
        "job_id": job_id,
        "target_table": tbl,
        "restored_rows": len(saved_rows),
        "rolled_back_at": ts,
    }


def _build_reconciliation_summary(
    conn: sqlite3.Connection,
    detected_table: str,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    row_stats: dict[str, Any],
) -> dict[str, Any]:
    """生成入库前财务与数量对账摘要，杜绝静默丢零、缺价与亏损盲入。"""
    tgt_to_src = {c["target_field"]: c["source_col"] for c in columns if c.get("target_field")}
    qty_col = (
        tgt_to_src.get("actual_qty")
        or tgt_to_src.get("on_hand_qty")
        or tgt_to_src.get("on_hand")
        or tgt_to_src.get("plan_qty")
        or ""
    )
    sku_col = tgt_to_src.get("sku_id", "")
    price_col = tgt_to_src.get("unit_price", "")
    cost_col = tgt_to_src.get("unit_cost", "")
    unit_col = tgt_to_src.get("unit", "")

    sku_price_map = {
        str(r["sku_id"]): float(r["unit_price"] or 0.0)
        for r in conn.execute("SELECT sku_id, unit_price FROM skus").fetchall()
    }

    total_qty = 0.0
    total_amount = 0.0
    missing_price_skus: set[str] = set()
    negative_margin_skus: set[str] = set()
    conversions: list[str] = []
    warnings: list[str] = []

    for r in rows[:2000]:
        sid = str(r.get(sku_col, "") or "").strip().upper() if sku_col else ""
        if qty_col:
            q, q_err, q_note = _parse_float_strict(r.get(qty_col))
            if q is not None and q_err is None and q >= 0:
                total_qty += q
                up = sku_price_map.get(sid, 0.0)
                if up > 0:
                    total_amount += q * up
                elif sid:
                    missing_price_skus.add(sid)
            if q_note and len(conversions) < 8:
                conversions.append(q_note)
        if detected_table == "skus":
            up, _, _ = _parse_float_strict(r.get(price_col)) if price_col else (None, None, None)
            uc, _, _ = _parse_float_strict(r.get(cost_col)) if cost_col else (None, None, None)
            if sid and (up is None or up <= 0):
                missing_price_skus.add(sid)
            if sid and up is not None and uc is not None and uc > up:
                negative_margin_skus.add(sid)
            if unit_col:
                uv = str(r.get(unit_col, "") or "").strip()
                if uv and uv not in ("箱", "标准箱"):
                    warnings.append(f"存在非箱单位「{uv}」，入库时将核验箱规换算表，缺换算系数将拦截进隔离池")

    if missing_price_skus:
        warnings.append(f"{len(missing_price_skus)} 个 SKU 缺少单价，入库后将标记为「待补财务主数据」而不捏造利润")
    if negative_margin_skus:
        warnings.append(f"检测到 {len(negative_margin_skus)} 个成本高于售价的亏损 SKU，将原样保留负毛利预警")

    return {
        "total_rows": len(rows),
        "valid_rows": int(row_stats.get("clean_rows", 0)),
        "quarantine_rows": int(row_stats.get("anomaly_rows", 0)),
        "total_qty_cases": round(total_qty, 1),
        "total_amount_yuan": round(total_amount, 2),
        "missing_price_skus": sorted(missing_price_skus)[:20],
        "missing_price_count": len(missing_price_skus),
        "negative_margin_skus": sorted(negative_margin_skus)[:20],
        "negative_margin_count": len(negative_margin_skus),
        "unit_conversions_applied": conversions,
        "warnings": list(dict.fromkeys(warnings)),
    }


def extract_uom_from_product_name(name: str, base_uom: str = "箱") -> dict[str, Any] | None:
    """从单条品名规格（如 `245ml×24瓶/箱`、`12PCS/套`）提取单位换算建议。"""
    res = suggest_unit_conversions_from_names([{"sku_name": name}], base_uom=base_uom)
    return res[0] if res else None


def suggest_unit_conversions_from_names(
    rows: list[dict[str, Any]],
    *,
    base_uom: str = "箱",
) -> list[dict[str, Any]]:
    """从品名规格（如 `245ml×24瓶/箱`、`12PCS/套`）自动提取单位换算建议，零硬编码。"""
    pattern = re.compile(r"(\d+(?:\.\d+)?)\s*(瓶|盒|袋|听|支|罐|件|个|包|PCS|pcs|片|套)\s*/\s*(箱|套|托|打|组|盒|提|包|板)")
    seen: set[tuple[str, str]] = set()
    suggestions: list[dict[str, Any]] = []
    for r in rows:
        name = str(r.get("sku_name") or r.get("品名规格") or r.get("存货名称") or r.get("商品名称") or "")
        sku_id = str(r.get("sku_id") or r.get("存货编码") or r.get("料号") or "*").strip() or "*"
        for m in pattern.finditer(name):
            qty = float(m.group(1))
            sub_u = m.group(2)
            pack_u = m.group(3)
            if qty <= 0:
                continue
            if pack_u == base_uom:
                key = (sku_id, sub_u)
                if key not in seen:
                    seen.add(key)
                    suggestions.append({
                        "sku_id": sku_id,
                        "unit_name": sub_u,
                        "factor_to_base": round(1.0 / qty, 6),
                        "pack_factor": qty,
                        "notes": f"1{pack_u}={qty:g}{sub_u}",
                    })
            elif sub_u == base_uom:
                key = (sku_id, pack_u)
                if key not in seen:
                    seen.add(key)
                    suggestions.append({
                        "sku_id": sku_id,
                        "unit_name": pack_u,
                        "factor_to_base": qty,
                        "pack_factor": qty,
                        "notes": f"1{pack_u}={qty:g}{sub_u}",
                    })
    return suggestions


def ingest_canonical_enterprise_pack(
    conn: sqlite3.Connection,
    payload: dict[str, Any],
    *,
    actor: str = "导入网关",
) -> dict[str, Any]:
    """标准化 canonical-v1 企业快照/开账包幂等导入（支持任意行业自定义包、NULL/9999 保质期往返）。"""
    from backend.app.core import industry_packs
    from backend.app.db.cache import bump_write_version

    if not isinstance(payload, dict):
        raise ValueError("canonical payload 必须是 JSON 对象")

    stats: dict[str, int] = {}

    # 0. 可选注册自定义行业包
    custom_pack = payload.get("custom_industry_pack")
    if isinstance(custom_pack, dict) and custom_pack.get("pack_id"):
        industry_packs.register_custom_industry_pack(conn, custom_pack, actor=actor)
        stats["custom_industry_pack"] = 1

    # 1. 企业档案
    ent = payload.get("enterprise") or {}
    if isinstance(ent, dict) and ent:
        pack_id = str(ent.get("industry_pack_id") or "").strip()
        ent_name = str(ent.get("enterprise_name") or "").strip()
        as_of = str(ent.get("as_of_date") or "").strip()[:10]
        base_uom = str(ent.get("base_uom") or "").strip()
        conn.execute(
            """
            INSERT INTO enterprise_config (id, enterprise_name, industry_tpl, as_of_date, updated_at)
            VALUES (1, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                enterprise_name = CASE WHEN excluded.enterprise_name != '' THEN excluded.enterprise_name ELSE enterprise_config.enterprise_name END,
                industry_tpl = CASE WHEN excluded.industry_tpl != '' THEN excluded.industry_tpl ELSE enterprise_config.industry_tpl END,
                as_of_date = CASE WHEN excluded.as_of_date != '' THEN excluded.as_of_date ELSE enterprise_config.as_of_date END,
                updated_at = excluded.updated_at
            """,
            (ent_name, pack_id, as_of, now_iso()),
        )
        if pack_id:
            try:
                industry_packs.switch_industry_pack(conn, pack_id, actor=actor)
            except ValueError:
                pass
        if base_uom:
            industry_packs.update_platform_uom(conn, {"base_uom": base_uom, "base_unit": base_uom}, actor=actor)

    def _upsert_rows(table: str, rows: list[dict[str, Any]], pk_cols: tuple[str, ...]) -> int:
        if not rows:
            return 0
        from backend.app.db.adapter import table_columns

        valid_cols = set(table_columns(conn, table))
        pk_set = set(pk_cols)
        inserted = 0
        for r in rows:
            if not isinstance(r, dict):
                continue
            filtered = {k: v for k, v in r.items() if k in valid_cols and not (k == "id" and table in ("bom_items", "sales_history", "sku_unit_conversions"))}
            if not filtered:
                continue
            cols = list(filtered.keys())
            placeholders = ", ".join("?" for _ in cols)
            col_sql = ", ".join(cols)
            if pk_cols and all(p in filtered for p in pk_cols):
                update_cols = [c for c in cols if c not in pk_set]
                if update_cols:
                    set_sql = ", ".join(f"{c} = excluded.{c}" for c in update_cols)
                    sql = f"INSERT INTO {table} ({col_sql}) VALUES ({placeholders}) ON CONFLICT({', '.join(pk_cols)}) DO UPDATE SET {set_sql}"
                else:
                    sql = f"INSERT INTO {table} ({col_sql}) VALUES ({placeholders}) ON CONFLICT DO NOTHING"
            else:
                sql = f"INSERT INTO {table} ({col_sql}) VALUES ({placeholders})"
            conn.execute(sql, [filtered[c] for c in cols])
            inserted += 1
        return inserted

    table_specs: list[tuple[str, tuple[str, ...]]] = [
        ("factories", ("factory_code",)),
        ("warehouses", ("warehouse_code",)),
        ("channels", ("channel_name",)),
        ("production_lines", ("line_code",)),
        ("sku_unit_conversions", ("sku_id", "unit_name")),
        ("skus", ("sku_id",)),
        ("materials", ("material_id",)),
        ("bom_items", ("sku_id", "material_id")),
        ("warehouse_sku_stock", ("warehouse_code", "sku_id")),
        ("finished_goods_inventory", ("sku_id",)),
        ("material_inventory", ("material_id",)),
        ("sales_history", ()),
        ("work_orders", ("mo_id",)),
        ("event_calendar", ("event_id",)),
    ]

    # 兼容别名字段 (unit_conversions -> sku_unit_conversions)
    uc_rows = payload.get("sku_unit_conversions") or payload.get("unit_conversions") or []
    for tbl, pks in table_specs:
        src_rows = uc_rows if tbl == "sku_unit_conversions" else (payload.get(tbl) or [])
        if tbl == "bom_items":
            norm_bom = []
            for b in src_rows:
                nb = dict(b)
                if "usage_per_unit" not in nb and "qty_per_unit" in nb:
                    nb["usage_per_unit"] = nb.pop("qty_per_unit")
                norm_bom.append(nb)
            src_rows = norm_bom
        if tbl == "sales_history" and src_rows:
            conn.execute("DELETE FROM sales_history")
        if src_rows:
            stats[tbl] = _upsert_rows(tbl, src_rows, pks)

    bump_write_version(conn)
    append_audit(
        conn,
        actor=actor,
        action_type="标准企业数据包导入",
        target_obj=str((ent or {}).get("enterprise_name") or "canonical-v1"),
        before_val="",
        after_val=json.dumps(stats, ensure_ascii=False)[:220],
        approval_status="已生效",
        notes="WP-D5 canonical-v1 幂等回灌",
    )
    return {"status": "ok", "imported": stats}
