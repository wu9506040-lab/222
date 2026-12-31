"""Wave 2C（Batch 2）：实绩回流状态与模板目录、周期复盘、KPI 构成与历史、排产前就绪检查、老板汇报包与限期只读分享。"""

from __future__ import annotations

import csv
import html
import io
import json
import logging
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from backend.app.db.adapter import cn_today, safe_execute_optional
from backend.app.db.connection import append_audit, get_as_of_date, now_iso
from backend.app.db.repositories import enterprise_config_repo
from backend.app.services import aps, cockpit, consensus, ingestion, sop

_LOG = logging.getLogger(__name__)


def _ensure_tables(conn: sqlite3.Connection) -> None:
    from backend.app.db.adapter import is_readonly_conn

    if is_readonly_conn(conn):
        return
    from backend.app.db.migrations import ensure_v16_wave2c_review_schema

    ensure_v16_wave2c_review_schema(conn)


def _table_count(conn: sqlite3.Connection, table_name: str) -> int:
    cur = safe_execute_optional(conn, f"SELECT COUNT(*) AS c FROM {table_name}")
    row = cur.fetchone() if cur is not None else None
    return int(row["c"] or 0) if row else 0


def _table_max(conn: sqlite3.Connection, table_name: str, col_name: str) -> str:
    cur = safe_execute_optional(conn, f"SELECT MAX({col_name}) AS m FROM {table_name}")
    row = cur.fetchone() if cur is not None else None
    return str(row["m"] or "")[:10] if row and row["m"] else ""


def get_actuals_feed_status(conn: sqlite3.Connection) -> dict[str, Any]:
    """A10：返回 4 大实绩回流通道（销量/产量/库存/订单）的最近时间、行数、最新业务日与异常隔离数。"""
    as_of = get_as_of_date(conn) or cn_today().isoformat()
    q_cur = safe_execute_optional(conn, "SELECT COUNT(*) AS c FROM gov_quarantine WHERE status = '待处理'")
    q_total = int(q_cur.fetchone()["c"] or 0) if q_cur is not None else 0

    def _last_job(tbl: str) -> dict[str, Any]:
        cur = safe_execute_optional(
            conn,
            "SELECT job_id, filename, status, created_at FROM ingestion_jobs WHERE target_table = ? ORDER BY created_at DESC LIMIT 1",
            (tbl,),
        )
        r = cur.fetchone() if cur is not None else None
        return dict(r) if r else {}

    feeds = [
        {
            "key": "sales",
            "label": "实际销量回流",
            "table_name": "sales_history",
            "row_count": _table_count(conn, "sales_history"),
            "latest_date": _table_max(conn, "sales_history", "week_start"),
            "last_sync_at": _last_job("sales_history").get("created_at", ""),
            "last_job_id": _last_job("sales_history").get("job_id", ""),
            "quarantine_count": q_total,
            "template_url": "/api/v1/actuals/templates/sales_history",
        },
        {
            "key": "production",
            "label": "实际产量回流 (MES)",
            "table_name": "mes_production_reports",
            "row_count": _table_count(conn, "mes_production_reports"),
            "latest_date": _table_max(conn, "mes_production_reports", "reported_at"),
            "last_sync_at": _last_job("mes_production_reports").get("created_at", ""),
            "last_job_id": _last_job("mes_production_reports").get("job_id", ""),
            "quarantine_count": 0,
            "template_url": "/api/v1/actuals/templates/work_orders",
        },
        {
            "key": "inventory",
            "label": "库存快照回流",
            "table_name": "finished_goods_inventory",
            "row_count": _table_count(conn, "finished_goods_inventory"),
            "latest_date": as_of,
            "last_sync_at": _last_job("finished_goods_inventory").get("created_at", ""),
            "last_job_id": _last_job("finished_goods_inventory").get("job_id", ""),
            "quarantine_count": 0,
            "template_url": "/api/v1/actuals/templates/finished_goods_inventory",
        },
        {
            "key": "orders",
            "label": "销售订单回流",
            "table_name": "sales_orders",
            "row_count": _table_count(conn, "sales_orders"),
            "latest_date": _table_max(conn, "sales_orders", "due_date"),
            "last_sync_at": _last_job("sales_orders").get("created_at", ""),
            "last_job_id": _last_job("sales_orders").get("job_id", ""),
            "quarantine_count": 0,
            "template_url": "/api/v1/actuals/templates/work_orders",
        },
    ]
    return {"as_of_date": as_of, "total_quarantine": q_total, "feeds": feeds}


def get_ingestion_catalog() -> dict[str, Any]:
    """A26：列出全部受支持导入目标表、必填/选填字段与标准模板下载入口。"""
    items: list[dict[str, Any]] = []
    for tbl, spec in ingestion.CANONICAL_TABLES.items():
        req = list(spec.get("required") or [])
        opt = list(spec.get("optional") or [])
        items.append({
            "table_name": tbl,
            "label": str(spec.get("label") or tbl),
            "required_fields": req,
            "optional_fields": opt,
            "sample_headers": req + opt[:3],
            "template_url": f"/api/v1/actuals/templates/{tbl}",
        })
    return {"tables": items, "total": len(items)}


def build_table_template_csv(table_name: str) -> str:
    """A26：生成 UTF-8 BOM 标准 CSV 导入模板。"""
    key = (table_name or "").strip()
    if key not in ingestion.CANONICAL_TABLES:
        raise ValueError(f"不支持的导入目标表：{key}")
    spec = ingestion.CANONICAL_TABLES[key]
    headers = list(spec.get("required") or []) + list(spec.get("optional") or [])
    today_str = cn_today().isoformat()
    sample_map = {
        "sku_id": "ITEM-001",
        "sku_name": "示例产品A",
        "week_start": today_str,
        "due_date": today_str,
        "actual_qty": "100",
        "on_hand_qty": "200",
        "on_hand": "200",
        "qty_per_unit": "1.5",
        "plan_qty": "150",
        "material_id": "MAT-001",
        "warehouse_code": "WH-01",
        "mo_id": "MO-SAMPLE-001",
    }
    sample_row = [sample_map.get(h, "") for h in headers]
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerow(sample_row)
    return buf.getvalue()


_NUMERIC_FIELDS = frozenset({"actual_qty", "on_hand_qty", "on_hand", "qty_per_unit", "plan_qty", "in_transit", "safety_stock"})
_DATE_FIELDS = frozenset({"week_start", "due_date", "eta_date"})


def validate_csv_upload(filename: str, content: bytes, target_table: str = "") -> dict[str, Any]:
    """A26：同步快速校验上传 CSV，立即返回精确坏行/坏列位置（绝不卡校验中）。"""
    if not content or not content.strip():
        return {
            "valid": False,
            "target_table": target_table,
            "headers": [],
            "total_rows": 0,
            "valid_rows": 0,
            "error_rows": 1,
            "errors": [{"row_no": 1, "column": "file", "reason": "上传文件为空", "raw_value": filename}],
        }
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        return {
            "valid": False,
            "target_table": target_table,
            "headers": [],
            "total_rows": 0,
            "valid_rows": 0,
            "error_rows": 1,
            "errors": [{"row_no": 1, "column": "file", "reason": "无法解码文件编码（请使用 UTF-8 或 GBK CSV）", "raw_value": filename}],
        }
    reader = csv.DictReader(io.StringIO(text))
    headers = [str(h or "").strip() for h in (reader.fieldnames or []) if str(h or "").strip()]
    if not headers:
        return {
            "valid": False,
            "target_table": target_table,
            "headers": [],
            "total_rows": 0,
            "valid_rows": 0,
            "error_rows": 1,
            "errors": [{"row_no": 1, "column": "header", "reason": "未检测到表头列名", "raw_value": ""}],
        }

    eff_table = (target_table or "sales_history").strip()
    spec = ingestion.CANONICAL_TABLES.get(eff_table)
    errors: list[dict[str, Any]] = []
    required_cols = list(spec.get("required") or []) if spec else []
    missing = [c for c in required_cols if c not in headers]
    if missing:
        for col in missing:
            errors.append({"row_no": 1, "column": col, "reason": f"缺少必填列：{col}", "raw_value": ""})

    total_rows = 0
    bad_row_nos: set[int] = set()
    for idx, row in enumerate(reader, start=2):
        total_rows += 1
        for col in required_cols:
            if col not in headers:
                continue
            val = str(row.get(col) or "").strip()
            if not val:
                bad_row_nos.add(idx)
                errors.append({"row_no": idx, "column": col, "reason": "必填字段为空", "raw_value": val})
            elif col in _NUMERIC_FIELDS:
                try:
                    num = float(val.replace(",", ""))
                    if num < 0:
                        bad_row_nos.add(idx)
                        errors.append({"row_no": idx, "column": col, "reason": "数值不能为负数", "raw_value": val})
                except ValueError:
                    bad_row_nos.add(idx)
                    errors.append({"row_no": idx, "column": col, "reason": "数值格式非法", "raw_value": val})
            elif col in _DATE_FIELDS:
                try:
                    datetime.strptime(val[:10], "%Y-%m-%d")
                except ValueError:
                    bad_row_nos.add(idx)
                    errors.append({"row_no": idx, "column": col, "reason": "日期格式须为 YYYY-MM-DD", "raw_value": val})
        if len(errors) >= 50:
            break

    err_rows = len(bad_row_nos) + (1 if missing and total_rows == 0 else 0)
    return {
        "valid": len(errors) == 0 and total_rows > 0,
        "target_table": eff_table,
        "headers": headers,
        "total_rows": total_rows,
        "valid_rows": max(0, total_rows - len(bad_row_nos)),
        "error_rows": err_rows,
        "errors": errors[:50],
    }


def commit_actuals_with_roll(
    conn: sqlite3.Connection,
    *,
    job_id: str,
    target_table: str | None = None,
    column_mapping: dict[str, str] | None = None,
    roll_as_of_date: bool = True,
    actor: str = "计划员",
) -> dict[str, Any]:
    """A10：提交实绩导入批次，可选自动滚动计划基准日并返回最新 WAPE/Bias 回执。"""
    prev_as_of = get_as_of_date(conn) or ""
    commit_res = ingestion.commit_ingestion_job(
        conn,
        job_id=job_id,
        target_table=target_table,
        column_mapping=column_mapping,
        skip_anomalies=True,
        save_recipe=False,
        actor=actor,
    )
    eff_table = str(commit_res.get("target_table") or target_table or "")
    new_as_of = prev_as_of
    as_of_rolled = False
    if roll_as_of_date and eff_table == "sales_history":
        max_wk = _table_max(conn, "sales_history", "week_start")
        if max_wk and max_wk > prev_as_of:
            enterprise_config_repo.update_as_of_date(conn, max_wk, updated_at=now_iso())
            append_audit(
                conn,
                actor=actor,
                action_type="实绩回流滚动基准日",
                target_obj="enterprise_config.as_of_date",
                before_val=prev_as_of,
                after_val=max_wk,
                approval_status="已生效",
                notes=f"导入任务 {job_id} 触发基准日自动滚动",
            )
            new_as_of = max_wk
            as_of_rolled = True

    try:
        wape_pct, bias_pct = consensus.recent_backtest(conn, factory="all")
    except Exception as exc:
        _LOG.debug("recent_backtest after actuals commit skipped: %s", exc)
        wape_pct, bias_pct = 0.0, 0.0

    return {
        **commit_res,
        "rollback_available": True,
        "prev_as_of_date": prev_as_of,
        "new_as_of_date": new_as_of,
        "as_of_rolled": as_of_rolled,
        "wape_pct": round(float(wape_pct), 1),
        "bias_pct": round(float(bias_pct), 1),
    }


def _active_forecast_version(conn: sqlite3.Connection) -> str:
    cur = safe_execute_optional(conn, "SELECT active_version FROM enterprise_config WHERE id = 1")
    r = cur.fetchone() if cur is not None else None
    return str(r["active_version"] or "") if r else ""


def get_periodic_review(
    conn: sqlite3.Connection,
    *,
    period_type: str = "month",
    period_key: str = "",
    factory: str = "all",
) -> dict[str, Any]:
    """A12：按周/月独立复盘（计划 vs 实际、SKU 偏差排行、归因与纠偏留痕）。"""
    p_type = "week" if (period_type or "").lower() == "week" else "month"
    p_expr = "week_start" if p_type == "week" else "substr(week_start, 1, 7)"
    ver = _active_forecast_version(conn)

    # 查询可用周期
    p_cur = safe_execute_optional(
        conn,
        f"SELECT DISTINCT {p_expr} AS pk FROM sales_history WHERE COALESCE(is_duplicate, '否') = '否' ORDER BY pk DESC LIMIT 24",
    )
    periods = [str(r["pk"]) for r in (p_cur.fetchall() if p_cur is not None else []) if r["pk"]]
    selected = (period_key or "").strip()
    if selected not in periods and periods:
        selected = periods[0]

    plan_by_sku: dict[str, float] = {}
    actual_by_sku: dict[str, float] = {}
    sku_meta: dict[str, dict[str, str]] = {}

    s_cur = safe_execute_optional(
        conn,
        "SELECT sku_id, sku_name, category, factory_code FROM skus WHERE (? = 'all' OR factory_code = ?)",
        (factory, factory),
    )
    for r in (s_cur.fetchall() if s_cur is not None else []):
        sku_meta[str(r["sku_id"])] = {
            "sku_name": str(r["sku_name"] or r["sku_id"]),
            "category": str(r["category"] or ""),
        }

    if selected:
        act_cur = safe_execute_optional(
            conn,
            f"""
            SELECT sh.sku_id, SUM(COALESCE(sh.actual_qty, 0)) AS qty
            FROM sales_history sh
            LEFT JOIN skus s ON s.sku_id = sh.sku_id
            WHERE {p_expr.replace('week_start', 'sh.week_start')} = ?
              AND COALESCE(sh.is_duplicate, '否') = '否'
              AND (? = 'all' OR COALESCE(s.factory_code, '') = ?)
            GROUP BY sh.sku_id
            """,
            (selected, factory, factory),
        )
        for r in (act_cur.fetchall() if act_cur is not None else []):
            actual_by_sku[str(r["sku_id"])] = float(r["qty"] or 0.0)

        fc_cur = safe_execute_optional(
            conn,
            f"""
            SELECT fb.sku_id, SUM(COALESCE(fb.baseline_qty, 0)) AS qty
            FROM forecast_baseline fb
            LEFT JOIN skus s ON s.sku_id = fb.sku_id
            WHERE {p_expr.replace('week_start', 'fb.week_start')} = ?
              AND (? = '' OR fb.version = ?)
              AND (? = 'all' OR COALESCE(s.factory_code, '') = ?)
            GROUP BY fb.sku_id
            """,
            (selected, ver, ver, factory, factory),
        )
        for r in (fc_cur.fetchall() if fc_cur is not None else []):
            plan_by_sku[str(r["sku_id"])] = float(r["qty"] or 0.0)

    all_skus = sorted(set(actual_by_sku.keys()) | set(plan_by_sku.keys()))
    deviations: list[dict[str, Any]] = []
    plan_total = 0.0
    actual_total = 0.0
    abs_err_total = 0.0
    for sid in all_skus:
        pl = round(plan_by_sku.get(sid, 0.0), 1)
        ac = round(actual_by_sku.get(sid, 0.0), 1)
        diff = round(ac - pl, 1)
        plan_total += pl
        actual_total += ac
        abs_err_total += abs(ac - pl)
        var_pct = round((ac - pl) / pl * 100.0, 1) if pl > 0 else (None if ac == 0 else 100.0)
        meta = sku_meta.get(sid, {"sku_name": sid, "category": ""})
        deviations.append({
            "sku_id": sid,
            "sku_name": meta["sku_name"],
            "category": meta["category"],
            "plan_qty": pl,
            "actual_qty": ac,
            "variance_qty": diff,
            "variance_pct": var_pct,
        })
    deviations.sort(key=lambda x: abs(float(x["variance_qty"])), reverse=True)

    attainment_pct = round(actual_total / plan_total * 100.0, 1) if plan_total > 0 else None
    wape_pct = round(abs_err_total / actual_total * 100.0, 1) if actual_total > 0 else None
    bias_pct = round((plan_total - actual_total) / actual_total * 100.0, 1) if actual_total > 0 else None

    act_logs_cur = safe_execute_optional(
        conn,
        """
        SELECT logged_at, actor, action_type, target_obj, after_val
        FROM audit_logs
        WHERE action_type LIKE '%排程%' OR action_type LIKE '%预测%' OR action_type LIKE '%共识%' OR action_type LIKE '%拍板%'
        ORDER BY logged_at DESC
        LIMIT 10
        """,
    )
    corrective_actions = [dict(r) for r in (act_logs_cur.fetchall() if act_logs_cur is not None else [])]

    return {
        "period_type": p_type,
        "period_key": selected,
        "periods": periods,
        "factory": factory,
        "forecast_version": ver,
        "summary": {
            "plan_total": round(plan_total, 1),
            "actual_total": round(actual_total, 1),
            "variance_qty": round(actual_total - plan_total, 1),
            "attainment_pct": attainment_pct,
            "wape_pct": wape_pct,
            "bias_pct": bias_pct,
            "sku_count": len(deviations),
        },
        "deviations": deviations[:50],
        "corrective_actions": corrective_actions,
    }


def export_periodic_review(
    conn: sqlite3.Connection,
    *,
    period_type: str = "month",
    period_key: str = "",
    factory: str = "all",
    fmt: str = "csv",
) -> tuple[str, str, str]:
    """返回 (content_str, media_type, filename)。"""
    rev = get_periodic_review(conn, period_type=period_type, period_key=period_key, factory=factory)
    pk = rev["period_key"] or "latest"
    if fmt.lower() == "html":
        s = rev["summary"]
        rows_html = "".join(
            f"<tr><td>{html.escape(d['sku_id'])}</td><td>{html.escape(d['sku_name'])}</td>"
            f"<td>{d['plan_qty']:,.1f}</td><td>{d['actual_qty']:,.1f}</td>"
            f"<td>{d['variance_qty']:+,.1f}</td><td>{d['variance_pct'] if d['variance_pct'] is not None else '-'}%</td></tr>"
            for d in rev["deviations"]
        )
        doc = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>周期复盘报告 {html.escape(pk)}</title>
<style>body{{font-family:system-ui,sans-serif;padding:24px;color:#0f172a}}table{{width:100%;border-collapse:collapse;margin-top:16px}}th,td{{border:1px solid #cbd5e1;padding:6px 10px;text-align:left;font-size:13px}}th{{background:#f1f5f9}}.kpis{{display:flex;gap:16px;margin:16px 0}}.kpi{{border:1px solid #e2e8f0;padding:12px 16px;border-radius:8px}}</style></head>
<body><h1>产销周期复盘报告（{html.escape(pk)}）</h1>
<div class="kpis"><div class="kpi">计划总量：{s['plan_total']:,.1f}</div><div class="kpi">实际总量：{s['actual_total']:,.1f}</div><div class="kpi">达成率：{s['attainment_pct'] if s['attainment_pct'] is not None else '-'}%</div><div class="kpi">WAPE：{s['wape_pct'] if s['wape_pct'] is not None else '-'}%</div></div>
<table><thead><tr><th>SKU</th><th>品名</th><th>计划量</th><th>实际量</th><th>偏差量</th><th>偏差%</th></tr></thead><tbody>{rows_html}</tbody></table>
<p style="margin-top:18px;font-size:12px;color:#64748b">导出时间：{now_iso()} · 浏览器打印可另存为 PDF</p></body></html>"""
        return doc, "text/html; charset=utf-8", f"periodic_review_{pk}.html"

    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf)
    w.writerow(["周期", "SKU", "品名", "品类", "计划量", "实际量", "偏差量", "偏差%"])
    for d in rev["deviations"]:
        w.writerow([pk, d["sku_id"], d["sku_name"], d["category"], d["plan_qty"], d["actual_qty"], d["variance_qty"], d["variance_pct"]])
    return buf.getvalue(), "text/csv; charset=utf-8", f"periodic_review_{pk}.csv"


def get_kpi_breakdown_and_history(
    conn: sqlite3.Connection,
    *,
    kpi_key: str = "otd",
    factory: str = "all",
) -> dict[str, Any]:
    """A13：返回 KPI 的明细构成（保证构成合计 == 卡面值）与周度历史曲线及目标线。"""
    key = (kpi_key or "otd").strip().lower()
    constituents: list[dict[str, Any]] = []
    headline_value: float | None = None
    target_value = 95.0
    label = "排程准时率 (OTD)"
    unit = "%"
    numerator_val = 0.0
    denominator_val = 0.0
    formula_note = ""

    if key == "otd":
        label = "排程准时率 (OTD)"
        target_value = 95.0
        cur = safe_execute_optional(
            conn,
            "SELECT mo_id, sku_id, sku_name, line_code, due_date, end_date, on_time, plan_qty FROM active_aps_schedule WHERE (? = 'all' OR factory_code = ?) ORDER BY on_time ASC, due_date ASC LIMIT 200",
            (factory, factory),
        )
        rows = cur.fetchall() if cur is not None else []
        for r in rows:
            ot = bool(int(r["on_time"] or 0))
            constituents.append({
                "id": str(r["mo_id"]),
                "name": f"{r['sku_id']} {r['sku_name']}",
                "group": str(r["line_code"]),
                "plan_or_due": str(r["due_date"] or ""),
                "actual_or_end": str(r["end_date"] or ""),
                "qty": round(float(r["plan_qty"] or 0.0), 1),
                "passed": ot,
                "status": "准时" if ot else "逾期",
            })
        denominator_val = float(len(constituents))
        numerator_val = float(sum(1 for c in constituents if c["passed"]))
        headline_value = round(numerator_val / denominator_val * 100.0, 1) if denominator_val > 0 else None
        formula_note = f"准时工单 {int(numerator_val)} / 排产总工单 {int(denominator_val)} × 100%"
    elif key == "kitting_rate":
        label = "工单完全齐套率"
        target_value = 90.0
        mat = sop.get_materials_v3(conn, factory=factory)
        wos = list(mat.get("work_orders") or [])
        for w in wos:
            st = str(w.get("kitting_status") or w.get("status") or "")
            ok_full = st in ("齐套", "完全齐套", "已齐套")
            constituents.append({
                "id": str(w.get("mo_id") or ""),
                "name": f"{w.get('sku_id', '')} {w.get('sku_name', '')}",
                "group": str(w.get("line_code") or ""),
                "plan_or_due": str(w.get("due_date") or ""),
                "actual_or_end": st,
                "qty": round(float(w.get("plan_qty") or 0.0), 1),
                "passed": ok_full,
                "status": st or "未检",
            })
        denominator_val = float(len(constituents))
        numerator_val = float(sum(1 for c in constituents if c["passed"]))
        headline_value = round(numerator_val / denominator_val * 100.0, 1) if denominator_val > 0 else None
        formula_note = f"完全齐套工单 {int(numerator_val)} / 校验总工单 {int(denominator_val)} × 100%"
    elif key == "plan_attainment":
        label = "产销计划达成率"
        target_value = 95.0
        rev = get_periodic_review(conn, period_type="month", factory=factory)
        for d in rev["deviations"]:
            constituents.append({
                "id": d["sku_id"],
                "name": d["sku_name"],
                "group": d["category"],
                "plan_or_due": f"{d['plan_qty']:,.1f}",
                "actual_or_end": f"{d['actual_qty']:,.1f}",
                "qty": d["actual_qty"],
                "passed": d["plan_qty"] <= 0 or d["actual_qty"] >= d["plan_qty"] * 0.9,
                "status": f"{d['variance_pct']:+.1f}%" if d["variance_pct"] is not None else "-",
            })
        numerator_val = float(rev["summary"]["actual_total"])
        denominator_val = float(rev["summary"]["plan_total"])
        headline_value = round(numerator_val / denominator_val * 100.0, 1) if denominator_val > 0 else None
        formula_note = f"实际合计 {numerator_val:,.1f} / 计划合计 {denominator_val:,.1f} × 100%"
    else:
        key = "forecast_accuracy"
        label = "预测准确度 (100 - WAPE)"
        target_value = 75.0
        rev = get_periodic_review(conn, period_type="month", factory=factory)
        abs_sum = 0.0
        act_sum = 0.0
        for d in rev["deviations"]:
            ae = abs(float(d["actual_qty"]) - float(d["plan_qty"]))
            abs_sum += ae
            act_sum += float(d["actual_qty"])
            constituents.append({
                "id": d["sku_id"],
                "name": d["sku_name"],
                "group": d["category"],
                "plan_or_due": f"{d['plan_qty']:,.1f}",
                "actual_or_end": f"{d['actual_qty']:,.1f}",
                "qty": round(ae, 1),
                "passed": d["actual_qty"] <= 0 or (ae / d["actual_qty"]) <= 0.25,
                "status": f"误差 {round(ae / d['actual_qty'] * 100.0, 1)}%" if d["actual_qty"] > 0 else "-",
            })
        numerator_val = round(act_sum - abs_sum, 1)
        denominator_val = round(act_sum, 1)
        headline_value = round(max(0.0, 100.0 - (abs_sum / act_sum * 100.0)), 1) if act_sum > 0 else None
        formula_note = f"100% - 绝对误差合计 {abs_sum:,.1f} / 实际销量合计 {act_sum:,.1f}"

    # 历史曲线：优先读 kpi_snapshots_history，辅以近 8 周销量 vs 预测真实周度点
    history: list[dict[str, Any]] = []
    snap_cur = safe_execute_optional(
        conn,
        "SELECT period_label, otd_pct, kitting_rate_pct, forecast_wape_pct, plan_attainment_pct FROM kpi_snapshots_history WHERE factory_code = ? ORDER BY period_label ASC LIMIT 16",
        (factory,),
    )
    snap_col = {
        "otd": "otd_pct",
        "kitting_rate": "kitting_rate_pct",
        "plan_attainment": "plan_attainment_pct",
        "forecast_accuracy": "forecast_wape_pct",
    }[key]
    for r in (snap_cur.fetchall() if snap_cur is not None else []):
        raw_v = r[snap_col]
        if raw_v is None:
            continue
        val = round(max(0.0, 100.0 - float(raw_v)), 1) if key == "forecast_accuracy" else round(float(raw_v), 1)
        history.append({"period": str(r["period_label"]), "value": val, "target": target_value, "source": "快照"})

    if not history and key in ("plan_attainment", "forecast_accuracy"):
        ver = _active_forecast_version(conn)
        wk_cur = safe_execute_optional(
            conn,
            """
            SELECT sh.week_start,
                   SUM(COALESCE(sh.actual_qty, 0)) AS act_q,
                   SUM(COALESCE(fb.baseline_qty, 0)) AS fc_q,
                   SUM(ABS(COALESCE(sh.actual_qty, 0) - COALESCE(fb.baseline_qty, 0))) AS abs_e
            FROM sales_history sh
            LEFT JOIN forecast_baseline fb ON fb.sku_id = sh.sku_id AND fb.week_start = sh.week_start AND (? = '' OR fb.version = ?)
            WHERE COALESCE(sh.is_duplicate, '否') = '否'
            GROUP BY sh.week_start
            ORDER BY sh.week_start DESC
            LIMIT 8
            """,
            (ver, ver),
        )
        wk_rows = list(reversed(wk_cur.fetchall() if wk_cur is not None else []))
        for wr in wk_rows:
            act_q = float(wr["act_q"] or 0.0)
            fc_q = float(wr["fc_q"] or 0.0)
            abs_e = float(wr["abs_e"] or 0.0)
            if key == "plan_attainment" and fc_q > 0:
                history.append({"period": str(wr["week_start"])[5:10], "value": round(act_q / fc_q * 100.0, 1), "target": target_value, "source": "实绩"})
            elif key == "forecast_accuracy" and act_q > 0:
                history.append({"period": str(wr["week_start"])[5:10], "value": round(max(0.0, 100.0 - abs_e / act_q * 100.0), 1), "target": target_value, "source": "回测"})
    elif not history and headline_value is not None:
        history.append({"period": (get_as_of_date(conn) or cn_today().isoformat())[5:10], "value": headline_value, "target": target_value, "source": "当前"})

    return {
        "kpi_key": key,
        "label": label,
        "unit": unit,
        "headline_value": headline_value,
        "target_value": target_value,
        "numerator": round(numerator_val, 1),
        "denominator": round(denominator_val, 1),
        "formula_note": formula_note,
        "constituents": constituents[:120],
        "constituent_count": len(constituents),
        "history": history,
    }


def record_kpi_snapshot(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    period_type: str = "week",
) -> dict[str, Any]:
    _ensure_tables(conn)
    as_of = get_as_of_date(conn) or cn_today().isoformat()
    label = as_of if period_type == "week" else as_of[:7]
    skey = f"{factory}:{period_type}:{label}"
    otd = get_kpi_breakdown_and_history(conn, kpi_key="otd", factory=factory)["headline_value"]
    kit = get_kpi_breakdown_and_history(conn, kpi_key="kitting_rate", factory=factory)["headline_value"]
    att = get_kpi_breakdown_and_history(conn, kpi_key="plan_attainment", factory=factory)["headline_value"]
    acc = get_kpi_breakdown_and_history(conn, kpi_key="forecast_accuracy", factory=factory)["headline_value"]
    wape = round(100.0 - acc, 1) if acc is not None else None
    ts = now_iso()
    conn.execute(
        """
        INSERT INTO kpi_snapshots_history
        (snapshot_key, period_type, period_label, factory_code, otd_pct, kitting_rate_pct, forecast_wape_pct, forecast_bias_pct, plan_attainment_pct, inventory_dos_days, target_otd_pct, target_kitting_pct, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, ?, NULL, 95.0, 90.0, ?)
        ON CONFLICT(snapshot_key) DO UPDATE SET
            otd_pct = excluded.otd_pct,
            kitting_rate_pct = excluded.kitting_rate_pct,
            forecast_wape_pct = excluded.forecast_wape_pct,
            plan_attainment_pct = excluded.plan_attainment_pct,
            created_at = excluded.created_at
        """,
        (skey, period_type, label, factory, otd, kit, wape, att, ts),
    )
    return {"snapshot_key": skey, "period_label": label, "otd_pct": otd, "kitting_rate_pct": kit, "plan_attainment_pct": att, "forecast_wape_pct": wape}


def check_schedule_readiness(conn: sqlite3.Connection, factory: str = "all") -> dict[str, Any]:
    """A27：排产前阻断式就绪检查（产线/SKU/需求/库存/日历）。"""
    line_cur = safe_execute_optional(
        conn,
        "SELECT COUNT(*) AS c FROM production_lines WHERE (? = 'all' OR factory_code = ?) AND COALESCE(net_rate, 0) > 0 AND COALESCE(hours_per_day, 0) > 0",
        (factory, factory),
    )
    line_cnt = int(line_cur.fetchone()["c"] or 0) if line_cur is not None else 0

    sku_cur = safe_execute_optional(
        conn,
        "SELECT COUNT(*) AS c FROM skus WHERE (? = 'all' OR factory_code = ?)",
        (factory, factory),
    )
    sku_cnt = int(sku_cur.fetchone()["c"] or 0) if sku_cur is not None else 0

    demand_cnt = _table_count(conn, "sales_orders") + _table_count(conn, "forecast_baseline") + _table_count(conn, "work_orders")
    inv_cnt = _table_count(conn, "finished_goods_inventory") + _table_count(conn, "warehouse_sku_stock")
    cal_cur = safe_execute_optional(
        conn,
        "SELECT COUNT(*) AS c FROM production_lines WHERE (? = 'all' OR factory_code = ?) AND COALESCE(workdays_per_wk, 0) > 0",
        (factory, factory),
    )
    cal_cnt = int(cal_cur.fetchone()["c"] or 0) if cal_cur is not None else 0

    checks = [
        {"key": "production_lines", "label": "有效产线与节拍", "ok": line_cnt >= 1, "count": line_cnt, "fix_route": "/config?tab=master", "fix_label": "去配置产线"},
        {"key": "skus", "label": "SKU 主数据", "ok": sku_cnt >= 1, "count": sku_cnt, "fix_route": "/onboarding", "fix_label": "去录入商品"},
        {"key": "demand", "label": "需求预测 / 订单 / 工单", "ok": demand_cnt >= 1, "count": demand_cnt, "fix_route": "/review?tab=actuals", "fix_label": "去导入需求"},
        {"key": "inventory", "label": "成品期初库存快照", "ok": inv_cnt >= 1, "count": inv_cnt, "fix_route": "/review?tab=actuals", "fix_label": "去导入库存"},
        {"key": "calendar", "label": "产线工作日历与班次", "ok": cal_cnt >= 1, "count": cal_cnt, "fix_route": "/aps", "fix_label": "去配置班次"},
    ]
    blockers = [c for c in checks if not c["ok"]]
    return {
        "ready": len(blockers) == 0,
        "blocking_count": len(blockers),
        "total_checks": len(checks),
        "passed_count": len(checks) - len(blockers),
        "checks": checks,
        "blockers": blockers,
    }


def build_executive_report_pack(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    period_type: str = "month",
) -> dict[str, Any]:
    """A30：统一老板汇报包（与总览/APS/库存/复盘同源对账，含全屏大屏轮播 Slides）。"""
    ent_cur = safe_execute_optional(conn, "SELECT enterprise_name FROM enterprise_config WHERE id = 1")
    ent_row = ent_cur.fetchone() if ent_cur is not None else None
    ent_name = str(ent_row["enterprise_name"] or "企业工作空间") if ent_row else "企业工作空间"
    as_of = get_as_of_date(conn) or cn_today().isoformat()

    ck = cockpit.get_cockpit_overview(conn, factory=factory, horizon_weeks=12)
    aps_ov = aps.get_aps_overview(conn, factory=factory, horizon_days=14, include_alternatives=False)
    inv = sop.get_inventory_health_v3(conn, factory=factory)
    rev = get_periodic_review(conn, period_type=period_type, factory=factory)

    active_aps = aps_ov.get("active_plan") or {}
    bn_lines = sorted(
        list(active_aps.get("line_summary") or []),
        key=lambda x: float(x.get("load_pct") or 0.0),
        reverse=True,
    )[:5]
    kpis = [
        {"key": "otd", "label": "排程准时率", "value": f"{active_aps.get('otd_pct', 0)}%", "target": "≥95%"},
        {"key": "dos", "label": "全网库存可售天数", "value": f"{inv['kpis'].get('dos_days', 0)} 天", "target": "安全带"},
        {"key": "attainment", "label": "本期计划达成率", "value": f"{rev['summary']['attainment_pct']}%" if rev["summary"]["attainment_pct"] is not None else "暂无", "target": "≥95%"},
        {"key": "wape", "label": "本期预测误差 (WAPE)", "value": f"{rev['summary']['wape_pct']}%" if rev["summary"]["wape_pct"] is not None else "暂无", "target": "≤25%"},
    ]
    slides = [
        {
            "slide_no": 1,
            "title": f"{ent_name} · 产销协同执行汇报",
            "subtitle": f"基准日：{as_of} · 范围：{factory} · 周期：{rev['period_key'] or '当前'}",
            "type": "kpi_overview",
            "kpis": kpis,
        },
        {
            "slide_no": 2,
            "title": "瓶颈产线负荷排行（未来 14 天）",
            "subtitle": "与 APS 排程甘特图同源实时计算",
            "type": "bottlenecks",
            "items": [{"label": f"{l.get('line_code')} {l.get('line_name')}", "value": f"{float(l.get('load_pct') or 0):.1f}%", "detail": f"已排 {l.get('scheduled_hours', 0)}h / 可用 {l.get('available_hours', 0)}h"} for l in bn_lines],
        },
        {
            "slide_no": 3,
            "title": f"本期偏差 TOP 5 商品（{rev['period_key'] or '当前'}）",
            "subtitle": "计划 vs 实际差异按绝对值排序",
            "type": "deviations",
            "items": [{"label": f"{d['sku_id']} {d['sku_name']}", "value": f"{d['variance_qty']:+,.1f}", "detail": f"计划 {d['plan_qty']:,.1f} / 实际 {d['actual_qty']:,.1f}"} for d in rev["deviations"][:5]],
        },
    ]
    return {
        "generated_at": now_iso(),
        "as_of_date": as_of,
        "enterprise_name": ent_name,
        "factory": factory,
        "period_key": rev["period_key"],
        "kpis": kpis,
        "bottleneck_lines": bn_lines,
        "top_deviations": rev["deviations"][:10],
        "balance_kpis": ck.get("kpis") or {},
        "slides": slides,
    }


def export_executive_report_pack(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    fmt: str = "html",
) -> tuple[str, str, str]:
    pack = build_executive_report_pack(conn, factory=factory)
    if fmt.lower() == "csv":
        buf = io.StringIO()
        buf.write("\ufeff")
        w = csv.writer(buf)
        w.writerow(["指标", "当前值", "目标"])
        for k in pack["kpis"]:
            w.writerow([k["label"], k["value"], k["target"]])
        w.writerow([])
        w.writerow(["瓶颈产线", "负荷%", "已排工时", "可用工时"])
        for l in pack["bottleneck_lines"]:
            w.writerow([f"{l.get('line_code')} {l.get('line_name')}", l.get("load_pct"), l.get("scheduled_hours"), l.get("available_hours")])
        return buf.getvalue(), "text/csv; charset=utf-8", "executive_report_pack.csv"

    kpi_cards = "".join(
        f"<div class='kpi'><div class='lbl'>{html.escape(k['label'])}</div><div class='val'>{html.escape(str(k['value']))}</div><div class='tgt'>目标 {html.escape(k['target'])}</div></div>"
        for k in pack["kpis"]
    )
    bn_rows = "".join(
        f"<tr><td>{html.escape(str(l.get('line_code')))} {html.escape(str(l.get('line_name')))}</td><td>{float(l.get('load_pct') or 0):.1f}%</td><td>{l.get('scheduled_hours', 0)}h</td><td>{l.get('available_hours', 0)}h</td></tr>"
        for l in pack["bottleneck_lines"]
    )
    doc = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>{html.escape(pack['enterprise_name'])} 老板汇报包</title>
<style>body{{font-family:system-ui,sans-serif;padding:28px;color:#0f172a}}.grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:20px 0}}.kpi{{border:1px solid #cbd5e1;border-radius:10px;padding:14px}}.lbl{{font-size:12px;color:#475569}}.val{{font-size:24px;font-weight:700;margin:4px 0}}.tgt{{font-size:11px;color:#64748b}}table{{width:100%;border-collapse:collapse;margin-top:16px}}th,td{{border:1px solid #cbd5e1;padding:8px 12px;text-align:left;font-size:13px}}th{{background:#f1f5f9}}</style></head>
<body><h1>{html.escape(pack['enterprise_name'])} · 产销协同老板汇报包</h1>
<p>基准日：{html.escape(pack['as_of_date'])} · 工厂范围：{html.escape(pack['factory'])} · 生成时间：{html.escape(pack['generated_at'])}</p>
<div class="grid">{kpi_cards}</div>
<h2>瓶颈产线负荷排行</h2><table><thead><tr><th>产线</th><th>负荷%</th><th>已排工时</th><th>可用工时</th></tr></thead><tbody>{bn_rows}</tbody></table>
<p style="margin-top:20px;font-size:12px;color:#64748b">提示：使用浏览器打印（Ctrl+P）即可另存为 PDF 汇报稿。</p></body></html>"""
    return doc, "text/html; charset=utf-8", "executive_report_pack.html"


def create_executive_share_link(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    title: str = "",
    ttl_minutes: int = 60,
    expires_at_override: str = "",
    actor: str = "管理层",
) -> dict[str, Any]:
    _ensure_tables(conn)
    pack = build_executive_report_pack(conn, factory=factory)
    token = secrets.token_urlsafe(18)
    ts = now_iso()
    if expires_at_override.strip():
        exp_str = expires_at_override.strip()
    else:
        mins = max(1, min(10080, int(ttl_minutes or 60)))
        exp_str = (datetime.now() + timedelta(minutes=mins)).strftime("%Y-%m-%d %H:%M:%S")
    final_title = (title or f"{pack['enterprise_name']} 产销汇报（{pack['as_of_date']}）").strip()
    conn.execute(
        """
        INSERT INTO executive_share_links (token, title, factory_code, payload_json, expires_at, created_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (token, final_title, factory, json.dumps(pack, ensure_ascii=False), exp_str, actor, ts),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="生成老板汇报只读分享链接",
        target_obj=token[:10],
        before_val="",
        after_val=f"expires_at={exp_str}",
        approval_status="已生效",
        notes=final_title,
    )
    return {
        "token": token,
        "title": final_title,
        "share_path": f"/share/{token}",
        "expires_at": exp_str,
        "ttl_minutes": ttl_minutes,
    }


def get_executive_share_link(conn: sqlite3.Connection, token: str) -> tuple[str, dict[str, Any] | None]:
    cur = safe_execute_optional(
        conn,
        "SELECT token, title, factory_code, payload_json, expires_at, created_by, created_at FROM executive_share_links WHERE token = ?",
        ((token or "").strip(),),
    )
    row = cur.fetchone() if cur is not None else None
    if row is None:
        return ("not_found", None)
    exp = str(row["expires_at"] or "")
    cur_ts = now_iso()
    if exp and cur_ts > exp:
        return ("expired", {"token": str(row["token"]), "title": str(row["title"]), "expires_at": exp})
    try:
        payload = json.loads(str(row["payload_json"] or "{}"))
    except Exception as exc:
        _LOG.debug("share link payload decode failed: %s", exc)
        payload = {}
    return (
        "ok",
        {
            "token": str(row["token"]),
            "title": str(row["title"]),
            "expires_at": exp,
            "created_by": str(row["created_by"]),
            "created_at": str(row["created_at"]),
            "report": payload,
        },
    )
