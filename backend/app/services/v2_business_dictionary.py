"""SCM v2 可执行业务数据字典服务（cfg_business_dictionary）与 30 天公式影响预览（GS-07）。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from backend.app.db.connection import now_iso
from backend.app.db.warehouse_client import get_warehouse_client
from backend.app.services.v2_schema import (
    DICTIONARY_CATEGORIES,
    dump_json_text,
    ensure_v2_control_plane_schema,
    parse_json_value,
)
from backend.app.services.v2_time import today_utc8_iso


class DictionaryError(ValueError):
    pass


def resolve_snapshot_date(
    tenant_id: str,
    *,
    requested_date: str | None = None,
    warehouse: Any | None = None,
) -> tuple[str, str]:
    """解析业务快照截止日：显式传入优先，否则取数仓最新发运日；数仓无数据时取 UTC+8 今日。

    返回 (YYYY-MM-DD, source)；数仓连接失败时让 WarehouseError 向上抛出，由路由映射为受控 503。
    """
    if requested_date:
        try:
            return date.fromisoformat(str(requested_date)[:10]).isoformat(), "requested"
        except ValueError as exc:
            raise DictionaryError("date_to 必须为 YYYY-MM-DD") from exc
    client = warehouse or get_warehouse_client()
    row = client.fetch_one(
        "SELECT MAX(ship_date) AS max_ship_date FROM dwd_scm_shipment_daily WHERE tenant_id = ?",
        (str(tenant_id),),
        tenant_id=str(tenant_id),
    )
    latest = (row or {}).get("max_ship_date")
    if latest:
        try:
            return date.fromisoformat(str(latest)[:10]).isoformat(), "warehouse_latest_snapshot"
        except ValueError as exc:
            raise DictionaryError(f"数仓最新发运日格式非法: {latest!r}") from exc
    return today_utc8_iso(), "utc8_today_no_snapshot"


def _row_to_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["formula_inputs_json"] = parse_json_value(d.get("formula_inputs_json"), None)
    d["preview_30d_impact_json"] = parse_json_value(d.get("preview_30d_impact_json"), None)
    return d


def list_dictionary_terms(
    conn: Any,
    tenant_id: str,
    *,
    term_code: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    ensure_v2_control_plane_schema(conn)
    sql = "SELECT * FROM cfg_business_dictionary WHERE tenant_id = ?"
    params: list[Any] = [str(tenant_id)]
    if term_code:
        sql += " AND term_code = ?"
        params.append(term_code)
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY term_code ASC, version_no DESC"
    return [_row_to_dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def get_dictionary_term_version(
    conn: Any, tenant_id: str, term_code: str, version_no: int
) -> dict[str, Any] | None:
    ensure_v2_control_plane_schema(conn)
    row = conn.execute(
        "SELECT * FROM cfg_business_dictionary WHERE tenant_id = ? AND term_code = ? AND version_no = ?",
        (str(tenant_id), str(term_code), int(version_no)),
    ).fetchone()
    return _row_to_dict(row) if row else None


def get_active_dictionary_term(
    conn: Any, tenant_id: str, term_code: str, *, effective_on: str | None = None
) -> dict[str, Any] | None:
    ensure_v2_control_plane_schema(conn)
    sql = (
        "SELECT * FROM cfg_business_dictionary WHERE tenant_id = ? AND term_code = ? AND status = 'ACTIVE'"
    )
    params: list[Any] = [str(tenant_id), str(term_code)]
    if effective_on:
        sql += " AND effective_from <= ?"
        params.append(str(effective_on))
    sql += " ORDER BY effective_from DESC, version_no DESC LIMIT 1"
    row = conn.execute(sql, tuple(params)).fetchone()
    return _row_to_dict(row) if row else None


def get_effective_dictionary_for_display(conn: Any, tenant_id: str) -> list[dict[str, Any]]:
    """主屏悬停字典读取入口：每个 term 仅返回当前生效 ACTIVE 版本。"""
    rows = list_dictionary_terms(conn, tenant_id, status="ACTIVE")
    latest: dict[str, dict[str, Any]] = {}
    for r in rows:
        code = str(r["term_code"])
        if code not in latest or (str(r["effective_from"]), int(r["version_no"])) > (
            str(latest[code]["effective_from"]),
            int(latest[code]["version_no"]),
        ):
            latest[code] = r
    return [latest[k] for k in sorted(latest)]


def evaluate_otif_expression(rows: list[dict[str, Any]], formula_expression: str) -> float:
    """GS-07 确定性公式求值：数量加权 SUM(on_time)/SUM(shipped) 或按物料等权 AVG_over_item。"""
    expr = str(formula_expression or "")
    total_on = sum(float(r.get("on_time_qty") or 0) for r in rows)
    total_shipped = sum(float(r.get("shipped_qty") or 0) for r in rows)
    if "avg_over_item" in expr.lower():
        buckets: dict[str, list[float]] = {}
        for r in rows:
            item = str(r.get("item_code") or "")
            b = buckets.setdefault(item, [0.0, 0.0])
            b[0] += float(r.get("on_time_qty") or 0)
            b[1] += float(r.get("shipped_qty") or 0)
        ratios = [b[0] / b[1] for b in buckets.values() if b[1] > 0]
        if not ratios:
            return 0.0
        return round(sum(ratios) / len(ratios), 4)
    if "sum(on_time_qty)" in expr.lower().replace(" ", "") and "sum(shipped_qty)" in expr.lower().replace(" ", ""):
        if total_shipped <= 0:
            return 0.0
        return round(total_on / total_shipped, 4)
    raise DictionaryError(f"不支持的 KPI 公式表达式（Phase 1 仅支持 GS-07 OTIF 口径）: {formula_expression!r}")


def per_item_otif(rows: list[dict[str, Any]]) -> dict[str, float]:
    buckets: dict[str, list[float]] = {}
    for r in rows:
        item = str(r.get("item_code") or "")
        b = buckets.setdefault(item, [0.0, 0.0])
        b[0] += float(r.get("on_time_qty") or 0)
        b[1] += float(r.get("shipped_qty") or 0)
    return {k: round(v[0] / v[1], 4) if v[1] > 0 else 0.0 for k, v in sorted(buckets.items())}


def preview_formula_version_30d(
    conn: Any,
    tenant_id: str,
    term_code: str,
    candidate_formula_expression: str,
    *,
    base_version_no: int | None = None,
    candidate_version_no: int | None = None,
    date_to: str | None = None,
    days: int = 30,
    persist: bool = True,
    shipment_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """GS-07：基于近 30 天历史发运对比候选公式与当前生效公式，历史确认快照严格不变。

    - date_to 缺省时动态取数仓最新发运日；数仓无数据时取 UTC+8 今日并返回明确的 no_data 结果；
    - 无生效字典版本或窗口内无发运事实时返回空值提示，绝不编造 0.0/100% 等伪指标。
    """
    ensure_v2_control_plane_schema(conn)
    if term_code != "otif_rate":
        raise DictionaryError(f"Phase 1 30 天预览仅实现 otif_rate，当前: {term_code}")
    end_iso, snapshot_source = resolve_snapshot_date(tenant_id, requested_date=date_to)
    end = date.fromisoformat(end_iso)
    start = end - timedelta(days=max(1, int(days)) - 1)
    base = get_active_dictionary_term(conn, tenant_id, term_code, effective_on=end_iso)
    if base_version_no is not None:
        base = get_dictionary_term_version(conn, tenant_id, term_code, base_version_no)
    if shipment_rows is None:
        shipment_rows = get_warehouse_client().table(
            "dwd_scm_shipment_daily",
            tenant_id,
            where="ship_date >= ? AND ship_date <= ?",
            params=(start.isoformat(), end_iso),
            order_by="ship_date",
        )
    base_preview = {
        "term_code": term_code,
        "base_version_no": int(base["version_no"]) if base else None,
        "candidate_version_no": candidate_version_no,
        "formula_old": str(base.get("formula_expression") or "") if base else "",
        "formula_new": candidate_formula_expression,
        "window_start": start.isoformat(),
        "window_end": end_iso,
        "window_days": int(days),
        "generated_for_snapshot": end_iso,
        "snapshot_source": snapshot_source,
    }
    if not base:
        return {
            **base_preview,
            "old_value": None,
            "new_value": None,
            "delta": None,
            "delta_pp": None,
            "by_item": {},
            "active_value_preserved": None,
            "no_data": True,
            "reason": "NO_ACTIVE_DICTIONARY_TERM",
            "message": "业务数据字典暂无生效版本，无法试算 30 天历史影响；请先在配置中心完成字典配置。",
        }
    if not shipment_rows:
        return {
            **base_preview,
            "old_value": None,
            "new_value": None,
            "delta": None,
            "delta_pp": None,
            "by_item": {},
            "active_value_preserved": None,
            "no_data": True,
            "reason": "NO_SHIPMENT_DATA",
            "message": "所选 30 天窗口内没有发运事实数据，无法试算历史影响。",
        }
    old_formula = str(base.get("formula_expression") or "")
    old_value = evaluate_otif_expression(shipment_rows, old_formula)
    new_value = evaluate_otif_expression(shipment_rows, candidate_formula_expression)
    delta = round(new_value - old_value, 4)
    preview = {
        **base_preview,
        "old_value": old_value,
        "new_value": new_value,
        "delta": delta,
        "delta_pp": round(delta * 100, 2),
        "by_item": per_item_otif(shipment_rows),
        "active_value_preserved": old_value,
        "no_data": False,
        "reason": "",
        "message": "",
    }
    if persist and candidate_version_no is not None:
        exists = get_dictionary_term_version(conn, tenant_id, term_code, candidate_version_no)
        if exists:
            conn.execute(
                "UPDATE cfg_business_dictionary SET preview_30d_impact_json = ?, updated_at = ? "
                "WHERE tenant_id = ? AND term_code = ? AND version_no = ?",
                (
                    dump_json_text(preview),
                    now_iso(),
                    str(tenant_id),
                    term_code,
                    int(candidate_version_no),
                ),
            )
    return preview


def create_dictionary_version(
    conn: Any,
    tenant_id: str,
    term_code: str,
    display_name_zh: str,
    term_category: str,
    plain_explanation_zh: str,
    *,
    formula_expression: str | None = None,
    formula_inputs_json: dict[str, Any] | None = None,
    version_no: int | None = None,
    effective_from: str | None = None,
    status: str = "DRAFT",
    updated_by: str = "system",
    preview_30d_impact_json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ensure_v2_control_plane_schema(conn)
    if term_category not in DICTIONARY_CATEGORIES:
        raise DictionaryError(f"非法 term_category: {term_category}")
    if status not in ("DRAFT", "ACTIVE", "ARCHIVED"):
        raise DictionaryError(f"非法 status: {status}")
    if not str(plain_explanation_zh or "").strip():
        raise DictionaryError("plain_explanation_zh 不能为空（悬停白话释义必填）")
    resolved_effective_from = str(effective_from or today_utc8_iso())[:10]
    try:
        date.fromisoformat(resolved_effective_from)
    except ValueError as exc:
        raise DictionaryError("effective_from 必须为 YYYY-MM-DD") from exc
    if version_no is None:
        row = conn.execute(
            "SELECT COALESCE(MAX(version_no), 0) AS m FROM cfg_business_dictionary WHERE tenant_id = ? AND term_code = ?",
            (str(tenant_id), str(term_code)),
        ).fetchone()
        version_no = int(row["m"] if row and row["m"] is not None else 0) + 1
    exists = conn.execute(
        "SELECT 1 FROM cfg_business_dictionary WHERE tenant_id = ? AND term_code = ? AND version_no = ?",
        (str(tenant_id), str(term_code), int(version_no)),
    ).fetchone()
    if exists:
        raise DictionaryError(f"{term_code} v{version_no} 已存在")
    conn.execute(
        """
        INSERT INTO cfg_business_dictionary
        (tenant_id, term_code, display_name_zh, term_category, plain_explanation_zh, formula_expression,
         formula_inputs_json, version_no, effective_from, preview_30d_impact_json, status, updated_by, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(tenant_id),
            str(term_code),
            display_name_zh,
            term_category,
            plain_explanation_zh,
            formula_expression,
            dump_json_text(formula_inputs_json) if formula_inputs_json is not None else None,
            int(version_no),
            resolved_effective_from,
            dump_json_text(preview_30d_impact_json) if preview_30d_impact_json is not None else None,
            status,
            updated_by,
            now_iso(),
        ),
    )
    if status == "ACTIVE":
        conn.execute(
            "UPDATE cfg_business_dictionary SET status = 'ARCHIVED' "
            "WHERE tenant_id = ? AND term_code = ? AND version_no != ? AND status = 'ACTIVE'",
            (str(tenant_id), str(term_code), int(version_no)),
        )
    return get_dictionary_term_version(conn, tenant_id, term_code, int(version_no)) or {}


def create_dictionary_draft_with_preview(
    conn: Any,
    tenant_id: str,
    term_code: str,
    display_name_zh: str,
    plain_explanation_zh: str,
    formula_expression: str,
    *,
    formula_inputs_json: dict[str, Any] | None = None,
    effective_from: str | None = None,
    updated_by: str = "system",
    date_to: str | None = None,
    days: int = 30,
) -> dict[str, Any]:
    """GS-07：创建 DRAFT 候选版本并自动写入 30 天影响预览；不改变任何 ACTIVE 口径。

    先完成预览计算（含数仓取数）再写 PG 草稿，确保断数仓时不会留下半成品草稿。
    """
    ensure_v2_control_plane_schema(conn)
    row = conn.execute(
        "SELECT COALESCE(MAX(version_no), 0) AS m FROM cfg_business_dictionary WHERE tenant_id = ? AND term_code = ?",
        (str(tenant_id), str(term_code)),
    ).fetchone()
    next_ver = int(row["m"] if row and row["m"] is not None else 0) + 1
    resolved_effective_from = str(effective_from or today_utc8_iso())[:10]
    preview = preview_formula_version_30d(
        conn,
        tenant_id,
        term_code,
        formula_expression,
        base_version_no=None,
        candidate_version_no=next_ver,
        date_to=date_to,
        days=days,
        persist=False,
    )
    create_dictionary_version(
        conn,
        tenant_id,
        term_code,
        display_name_zh,
        "KPI",
        plain_explanation_zh,
        formula_expression=formula_expression,
        formula_inputs_json=formula_inputs_json,
        version_no=next_ver,
        effective_from=resolved_effective_from,
        status="DRAFT",
        updated_by=updated_by,
        preview_30d_impact_json=preview,
    )
    return {"draft": get_dictionary_term_version(conn, tenant_id, term_code, next_ver), "preview": preview}


def activate_dictionary_version(
    conn: Any, tenant_id: str, term_code: str, version_no: int, *, actor: str = "planner"
) -> dict[str, Any]:
    ensure_v2_control_plane_schema(conn)
    row = get_dictionary_term_version(conn, tenant_id, term_code, version_no)
    if not row:
        raise DictionaryError(f"字典版本不存在: {term_code} v{version_no}")
    conn.execute(
        "UPDATE cfg_business_dictionary SET status = 'ARCHIVED', updated_by = ?, updated_at = ? "
        "WHERE tenant_id = ? AND term_code = ? AND status = 'ACTIVE' AND version_no != ?",
        (actor, now_iso(), str(tenant_id), str(term_code), int(version_no)),
    )
    conn.execute(
        "UPDATE cfg_business_dictionary SET status = 'ACTIVE', updated_by = ?, updated_at = ? "
        "WHERE tenant_id = ? AND term_code = ? AND version_no = ?",
        (actor, now_iso(), str(tenant_id), str(term_code), int(version_no)),
    )
    return get_dictionary_term_version(conn, tenant_id, term_code, version_no) or {}


def seed_dictionary_rows(conn: Any, rows: list[dict[str, Any]]) -> int:
    ensure_v2_control_plane_schema(conn)
    count = 0
    for row in rows:
        exists = conn.execute(
            "SELECT 1 FROM cfg_business_dictionary WHERE tenant_id = ? AND term_code = ? AND version_no = ?",
            (str(row["tenant_id"]), str(row["term_code"]), int(row["version_no"])),
        ).fetchone()
        if exists:
            continue
        conn.execute(
            """
            INSERT INTO cfg_business_dictionary
            (tenant_id, term_code, display_name_zh, term_category, plain_explanation_zh, formula_expression,
             formula_inputs_json, version_no, effective_from, preview_30d_impact_json, status, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(row["tenant_id"]),
                str(row["term_code"]),
                str(row["display_name_zh"]),
                str(row["term_category"]),
                str(row["plain_explanation_zh"]),
                row.get("formula_expression"),
                dump_json_text(row.get("formula_inputs_json")) if row.get("formula_inputs_json") is not None else None,
                int(row.get("version_no") or 1),
                str(row.get("effective_from") or today_utc8_iso())[:10],
                dump_json_text(row.get("preview_30d_impact_json"))
                if row.get("preview_30d_impact_json") is not None
                else None,
                str(row.get("status") or "ACTIVE"),
                str(row.get("updated_by") or "seed"),
                str(row.get("updated_at") or now_iso()),
            ),
        )
        count += 1
    return count
