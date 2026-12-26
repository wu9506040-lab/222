"""参数化统一指标注册表（v15.1 WP-01）。

设计原则：
- 单一真相源（SSOT）：14 个核心经营/产销/排产/库存指标全部经由此模块读取；
- 全面参数化：支持按 factory / category / horizon_weeks / version_id 动态计算，
  并接入 backend.app.db.cache.cached_read 实现跨进程写版本号缓存；
- 响应元数据：build_response_meta() 为所有核心读接口提供 {version_id, branch_id, computed_at, trace_id}。
"""

from __future__ import annotations

import uuid
from typing import Any

from backend.app.db.cache import cached_read
from backend.app.db.connection import now_iso

CORE_METRIC_CODES: tuple[str, ...] = (
    "demand_8w",
    "demand_12w",
    "net_gap",
    "matrix_gap",
    "fva_score",
    "wape",
    "bias",
    "kitting_rate",
    "effective_gap",
    "dos_days",
    "otd_14d",
    "bottleneck_line",
    "planned_output",
    "revenue_forecast",
)


def resolve_active_version_id(conn: Any, explicit_version_id: str | None = None) -> str:
    if explicit_version_id:
        return str(explicit_version_id)
    try:
        row = conn.execute(
            "SELECT version_id FROM plan_versions WHERE is_active = 1 ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if row and row["version_id"]:
            return str(row["version_id"])
    except Exception:
        pass
    try:
        ent = conn.execute("SELECT active_version FROM enterprise_config WHERE id = 1").fetchone()
        if ent and ent["active_version"]:
            return str(ent["active_version"])
    except Exception:
        pass
    return "v1.0"


def build_response_meta(
    conn: Any,
    *,
    branch_id: str = "main",
    version_id: str | None = None,
    trace_prefix: str = "kpi",
) -> dict[str, Any]:
    return {
        "version_id": resolve_active_version_id(conn, version_id),
        "branch_id": str(branch_id or "main"),
        "computed_at": now_iso(),
        "trace_id": f"trc-{trace_prefix}-{uuid.uuid4().hex[:12]}",
    }


def _compute_all_uncached(
    conn: Any,
    *,
    factory: str = "all",
    category: str = "all",
    horizon_weeks: int = 8,
    version_id: str | None = None,
) -> dict[str, Any]:
    from backend.app.services import aps, cockpit, sop

    fac = (factory or "all").strip() or "all"
    cat = (category or "all").strip() or "all"
    hw = max(4, min(52, int(horizon_weeks or 8)))
    # 保证 12 周窗口足够覆盖 demand_12w 与 demand_8w 同源切片
    ov_weeks = max(12, hw + 4)

    cockpit_ov = cockpit.get_cockpit_overview(
        conn,
        version=version_id,
        factory=fac,
        category=cat,
        horizon_weeks=ov_weeks,
    )
    kpis = cockpit_ov.get("kpis") or {}
    cap_weeks = (kpis.get("capacity_standard_hours") or {}).get("weeks") or []
    cap_8w = cap_weeks[:8]
    cap_12w = cap_weeks[:12]

    aps_ov = aps.get_aps_overview(conn, factory=fac, horizon_days=14, include_alternatives=False)
    active_aps = aps_ov.get("active_plan") or {}

    try:
        mat_v3 = sop.get_materials_v3(conn, version=version_id, factory=fac)
    except Exception:
        mat_v3 = {}

    mat_items = mat_v3.get("items") or mat_v3.get("materials") or []
    effective_gap = 0.0
    if isinstance(mat_items, list):
        for item in mat_items:
            if isinstance(item, dict):
                raw_gap = item.get("effective_gap")
                if raw_gap is None:
                    raw_gap = item.get("shortage_qty") or item.get("gap_qty") or 0.0
                effective_gap += max(0.0, float(raw_gap or 0.0))

    demand_8w = round(sum(float(w.get("demand_qty") or 0.0) for w in cap_8w), 1)
    if demand_8w <= 0.0:
        demand_8w = round(float(kpis.get("forecast_8w_total") or 0.0), 1)
    demand_12w = round(float(kpis.get("forecast_12w_total") or 0.0), 1)
    if demand_12w <= 0.0:
        demand_12w = round(sum(float(w.get("demand_qty") or 0.0) for w in cap_12w), 1)

    planned_output = round(
        sum(float(w.get("planned_output_qty") or w.get("planned_output_cases") or 0.0) for w in cap_8w),
        1,
    )
    net_gap = round(
        sum(
            float(
                w.get("net_gap_after_prebuild")
                if w.get("net_gap_after_prebuild") is not None
                else (w.get("bottleneck_gap_cases") or 0.0)
            )
            for w in cap_8w
        ),
        1,
    )
    matrix_gap = round(float(kpis.get("capacity_gap_units") or net_gap), 1)

    bn_line = ""
    bn_load = -1.0
    for w in cap_8w:
        lp = float(w.get("load_pct") or 0.0)
        if lp > bn_load and w.get("bottleneck_line"):
            bn_load = lp
            bn_line = str(w.get("bottleneck_line") or "")
    if not bn_line:
        line_loads = cockpit_ov.get("line_loads") or []
        if line_loads:
            bn_line = str(line_loads[0].get("line_code") or "")

    fva_score = round(float(kpis.get("fva_pt") or 0.0), 2)
    wape = round(float(kpis.get("wape_4w") if kpis.get("wape_4w") is not None else (kpis.get("backtest_wape_pct") or 0.0)), 2)
    bias = round(float(kpis.get("bias_4w") or 0.0), 2)
    kitting_rate = round(float(kpis.get("kitting_rate_pct") or 0.0), 1)
    dos_days = round(float(kpis.get("inventory_dos_days") or kpis.get("inventory_coverage_days") or 0.0), 1)
    otd_14d = round(float(active_aps.get("otd_pct") if active_aps.get("otd_pct") is not None else (kpis.get("aps_otd_pct") or 0.0)), 1)
    revenue_forecast = round(float(kpis.get("revenue_8w") or kpis.get("revenue_forecast") or 0.0), 1)

    return {
        "demand_8w": demand_8w,
        "demand_12w": demand_12w,
        "net_gap": net_gap,
        "matrix_gap": matrix_gap,
        "fva_score": fva_score,
        "wape": wape,
        "bias": bias,
        "kitting_rate": kitting_rate,
        "effective_gap": round(effective_gap, 1),
        "dos_days": dos_days,
        "otd_14d": otd_14d,
        "bottleneck_line": bn_line,
        "planned_output": planned_output,
        "revenue_forecast": revenue_forecast,
        "_scope": {
            "factory": fac,
            "category": cat,
            "horizon_weeks": hw,
            "version": str(cockpit_ov.get("version") or resolve_active_version_id(conn, version_id)),
        },
    }


def compute_all(
    conn: Any,
    *,
    factory: str = "all",
    category: str = "all",
    horizon_weeks: int = 8,
    version_id: str | None = None,
) -> dict[str, Any]:
    fac = (factory or "all").strip() or "all"
    cat = (category or "all").strip() or "all"
    hw = max(4, min(52, int(horizon_weeks or 8)))
    return cached_read(
        conn,
        "metrics_registry_all",
        (fac, cat, hw, version_id or ""),
        lambda: _compute_all_uncached(
            conn,
            factory=fac,
            category=cat,
            horizon_weeks=hw,
            version_id=version_id,
        ),
        ttl_sec=180.0,
    )


def compute(
    conn: Any,
    code: str,
    *,
    factory: str = "all",
    category: str = "all",
    horizon_weeks: int = 8,
    version_id: str | None = None,
) -> Any:
    if code not in CORE_METRIC_CODES:
        raise KeyError(f"未知核心指标：{code}")
    vals = compute_all(
        conn,
        factory=factory,
        category=category,
        horizon_weeks=horizon_weeks,
        version_id=version_id,
    )
    return vals[code]
