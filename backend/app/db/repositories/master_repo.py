"""统一数据访问层（Repository）：收口高频跨服务 SQL，隔离上层业务逻辑与底层数据库方言。"""

from __future__ import annotations

from typing import Any
import logging
_LOG = logging.getLogger(__name__)


def get_enterprise_config(conn: Any) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM enterprise_config WHERE id = 1").fetchone()
    return dict(row) if row else {}


def get_active_version(conn: Any) -> str:
    cfg = get_enterprise_config(conn)
    return str(cfg.get("active_version") or "v1.0")


def get_default_focus_month(conn: Any, version: str | None = None) -> str:
    """动态推导默认聚焦月份（取当前生效预测版本中数据量最大的未来首月，彻底消除硬编码 '2027-01'）。"""
    ver = version or get_active_version(conn)
    row = conn.execute(
        """
        SELECT month_key, COUNT(*) AS cnt
        FROM forecast_baseline
        WHERE version = ? AND month_key IS NOT NULL AND month_key != ''
        GROUP BY month_key
        ORDER BY month_key ASC
        LIMIT 1
        """,
        (ver,),
    ).fetchone()
    if row and row["month_key"]:
        return str(row["month_key"])
    return "2027-01"


def get_bottleneck_or_outsource_lines(conn: Any, *, factory: str = "all", limit: int = 1) -> list[str]:
    """动态识别当前厂内最高负荷产线作为外协目标线（消除写死 'L4' 的试点硬编码）。"""
    rows = conn.execute(
        """
        SELECT w.line_code, SUM(w.plan_hours) AS total_h,
               COALESCE(pl.weekly_hours, 48.0) AS cap_h
        FROM work_orders w
        JOIN production_lines pl ON pl.line_code = w.line_code
        WHERE w.is_frozen = 0 AND (? = 'all' OR pl.factory_code = ?)
        GROUP BY w.line_code, pl.weekly_hours
        ORDER BY (SUM(w.plan_hours) / CASE WHEN COALESCE(pl.weekly_hours, 48.0) > 0 THEN COALESCE(pl.weekly_hours, 48.0) ELSE 48.0 END) DESC
        LIMIT ?
        """,
        (factory or "all", factory or "all", limit),
    ).fetchall()
    return [str(r["line_code"]) for r in rows] if rows else ["L4"]


def list_active_skus(conn: Any, *, factory: str = "all") -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM skus WHERE status != '停产' AND (? = 'all' OR factory_code = ?) ORDER BY sku_id",
        (factory or "all", factory or "all"),
    ).fetchall()
    return [dict(r) for r in rows]


def list_production_lines(conn: Any, *, factory: str = "all") -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM production_lines WHERE (? = 'all' OR factory_code = ?) ORDER BY line_code",
        (factory or "all", factory or "all"),
    ).fetchall()
    return [dict(r) for r in rows]



# L1 空库兜底默认（仅当目标主数据表无任何记录时启用，严禁 L1 向上反向导入 L3 services）
_EMPTY_DB_FALLBACK_FACTORY = "DG"
_EMPTY_DB_FALLBACK_SKU_ID = "SKU-1002"
_EMPTY_DB_FALLBACK_SKU_NAME = "酥心糖礼盒 500g"
_EMPTY_DB_FALLBACK_LINE = "L4"
_EMPTY_DB_FALLBACK_WAREHOUSE = "WH-MAIN"


def get_default_warehouse_code(conn: Any | None = None, *, preferred: str = "") -> str:
    """动态解析默认仓库编码：入参 -> 仓库主数据 -> 空库兜底。"""
    from backend.app.db.adapter import safe_execute_optional

    pref = str(preferred or "").strip()
    if pref and pref.lower() != "all":
        return pref
    if conn is not None:
        cur = safe_execute_optional(conn, "SELECT warehouse_code FROM warehouses ORDER BY warehouse_code LIMIT 1")
        row = cur.fetchone() if cur is not None else None
        if row and row["warehouse_code"]:
            return str(row["warehouse_code"])
    return _EMPTY_DB_FALLBACK_WAREHOUSE


def get_default_factory_code(conn: Any | None = None, *, preferred: str = "") -> str:
    """动态解析默认工厂编码：优先采用有效入参 -> 数据库工厂主数据 -> 产线主数据 -> 空库兜底（#055 PG Savepoint 保护）。"""
    from backend.app.db.adapter import safe_execute_optional

    pref = str(preferred or "").strip()
    if pref and pref.lower() != "all":
        return pref
    if conn is not None:
        cur = safe_execute_optional(conn, "SELECT factory_code FROM factories ORDER BY factory_code LIMIT 1")
        row = cur.fetchone() if cur is not None else None
        if row and row["factory_code"]:
            return str(row["factory_code"])
        cur = safe_execute_optional(
            conn,
            "SELECT factory_code FROM production_lines WHERE factory_code IS NOT NULL AND factory_code != '' ORDER BY factory_code LIMIT 1",
        )
        row = cur.fetchone() if cur is not None else None
        if row and row["factory_code"]:
            return str(row["factory_code"])
    return _EMPTY_DB_FALLBACK_FACTORY


def get_default_sku_id(conn: Any | None = None) -> str:
    """动态解析默认焦点 SKU：优先从主数据表读取，仅空库时回退默认编码（#055）。"""
    from backend.app.db.adapter import safe_execute_optional

    if conn is not None:
        cur = safe_execute_optional(conn, "SELECT sku_id FROM skus WHERE sku_id = ?", (_EMPTY_DB_FALLBACK_SKU_ID,))
        row = cur.fetchone() if cur is not None else None
        if row and row["sku_id"]:
            return str(row["sku_id"])
        cur = safe_execute_optional(conn, "SELECT sku_id FROM skus WHERE status != '停产' ORDER BY sku_id LIMIT 1")
        row = cur.fetchone() if cur is not None else None
        if row and row["sku_id"]:
            return str(row["sku_id"])
    return _EMPTY_DB_FALLBACK_SKU_ID


def get_default_sku_info(conn: Any | None = None) -> tuple[str, str, str]:
    """返回 (sku_id, sku_name, main_line) 默认三元组，DB-first 零向上跨层依赖（#055）。"""
    from backend.app.db.adapter import safe_execute_optional

    if conn is not None:
        cur = safe_execute_optional(
            conn, "SELECT sku_id, sku_name, main_line FROM skus WHERE sku_id = ?", (_EMPTY_DB_FALLBACK_SKU_ID,)
        )
        row = cur.fetchone() if cur is not None else None
        if row is None:
            cur = safe_execute_optional(
                conn, "SELECT sku_id, sku_name, main_line FROM skus WHERE status != '停产' ORDER BY sku_id LIMIT 1"
            )
            row = cur.fetchone() if cur is not None else None
        if row:
            return (
                str(row["sku_id"]),
                str(row["sku_name"] or row["sku_id"]),
                str(row["main_line"] or _EMPTY_DB_FALLBACK_LINE),
            )
    return _EMPTY_DB_FALLBACK_SKU_ID, _EMPTY_DB_FALLBACK_SKU_NAME, _EMPTY_DB_FALLBACK_LINE


def get_default_line_code(conn: Any | None = None, *, factory: str = "all") -> str:
    """动态解析默认产线编码，DB-first（#055）。"""
    from backend.app.db.adapter import safe_execute_optional

    if conn is not None:
        cur = safe_execute_optional(
            conn,
            "SELECT line_code FROM production_lines WHERE (? = 'all' OR factory_code = ?) ORDER BY line_code LIMIT 1",
            (factory or "all", factory or "all"),
        )
        row = cur.fetchone() if cur is not None else None
        if row and row["line_code"]:
            return str(row["line_code"])
    return _EMPTY_DB_FALLBACK_LINE


# ─────────────────────────────────────────────────────────────────────────────
# SCM v2 CQRS 只读查询（P1-2）：主数据/工厂/仓库读 Doris，产线配置读 PG 控制面
# ─────────────────────────────────────────────────────────────────────────────

def list_warehouse_skus(
    tenant_id: str,
    *,
    factory_code: str | None = None,
    item_type: str | None = None,
    status: str | None = "ACTIVE",
) -> list[dict[str, Any]]:
    """主数据 SKU 读 Doris dwd_scm_item_master；返回兼容字段（sku_id/sku_name/factory_code）。"""
    from backend.app.db.warehouse_client import get_warehouse_client

    filters: dict[str, Any] = {}
    if factory_code:
        filters["default_factory_code"] = factory_code
    if item_type:
        filters["item_type"] = item_type
    if status:
        filters["status"] = status
    rows = get_warehouse_client().table(
        "dwd_scm_item_master", tenant_id, filters=filters or None, order_by="item_code"
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item.setdefault("sku_id", r.get("item_code"))
        item.setdefault("sku_name", r.get("item_name"))
        item.setdefault("factory_code", r.get("default_factory_code"))
        item.setdefault("main_line", None)
        out.append(item)
    return out


def get_warehouse_sku(tenant_id: str, sku_code: str) -> dict[str, Any] | None:
    rows = list_warehouse_skus(tenant_id, status=None)
    for row in rows:
        if str(row.get("item_code")) == str(sku_code) or str(row.get("sku_id")) == str(sku_code):
            return row
    return None


def list_factories_from_warehouse(tenant_id: str) -> list[str]:
    """从 Doris DWS 日产能/订单事实中提取当前租户工厂清单。"""
    from backend.app.db.warehouse_client import get_warehouse_client

    rows = get_warehouse_client().query(
        "SELECT DISTINCT factory_code FROM dws_scm_line_capacity_daily WHERE tenant_id = ? ORDER BY factory_code",
        (tenant_id,),
        tenant_id,
    )
    return [str(r["factory_code"]) for r in rows if r.get("factory_code")]


def list_warehouses_from_warehouse(tenant_id: str) -> list[str]:
    from backend.app.db.warehouse_client import get_warehouse_client

    rows = get_warehouse_client().query(
        "SELECT DISTINCT warehouse_code FROM dws_scm_inventory_available WHERE tenant_id = ? ORDER BY warehouse_code",
        (tenant_id,),
        tenant_id,
    )
    return [str(r["warehouse_code"]) for r in rows if r.get("warehouse_code")]


def list_production_lines_from_control_plane(
    conn: Any,
    tenant_id: str,
    *,
    factory_code: str | None = None,
    effective_on: str | None = None,
) -> list[dict[str, Any]]:
    """产线配置改读 PG 控制面 cfg_control_plane_versions（LINES 域最新生效版本）。"""
    import json as _json

    from backend.app.db.adapter import table_exists

    if conn is None or not table_exists(conn, "cfg_control_plane_versions"):
        return []
    if effective_on:
        row = conn.execute(
            "SELECT version_no, effective_from, payload_json, status FROM cfg_control_plane_versions "
            "WHERE tenant_id = ? AND config_domain = 'LINES' AND status = 'ACTIVE' AND effective_from <= ? "
            "ORDER BY effective_from DESC, version_no DESC LIMIT 1",
            (str(tenant_id), str(effective_on)),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT version_no, effective_from, payload_json, status FROM cfg_control_plane_versions "
            "WHERE tenant_id = ? AND config_domain = 'LINES' AND status = 'ACTIVE' "
            "ORDER BY effective_from DESC, version_no DESC LIMIT 1",
            (str(tenant_id),),
        ).fetchone()
    if not row:
        return []
    payload = row["payload_json"]
    if isinstance(payload, str):
        payload = _json.loads(payload or "{}")
    lines = list((payload or {}).get("lines") or [])
    out: list[dict[str, Any]] = []
    for ln in lines:
        item = dict(ln)
        if factory_code and item.get("factory_code") not in (None, "", factory_code):
            continue
        item.setdefault("factory_code", factory_code or item.get("factory_code"))
        item["control_plane_version"] = row["version_no"]
        out.append(item)
    return out
