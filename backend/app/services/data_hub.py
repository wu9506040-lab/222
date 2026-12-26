"""数据中台治理底座：跨系统主数据编码映射（MDM: ERP/WMS/MES/OMS 编码统一）与统一指标口径语义字典。"""

from __future__ import annotations

import uuid
from typing import Any

from backend.app.db.connection import now_iso

DEFAULT_MDM_MAPPINGS: list[tuple[str, str, str, str, str]] = [
    ("sku", "SKU-1001", "金蝶ERP", "KD-TG-001", "经典奶糖标准装"),
    ("sku", "SKU-1002", "金蝶ERP", "KD-LH-002", "高端年货坚果礼盒"),
    ("sku", "SKU-1002", "抖音OMS", "DY-6901002", "过年坚果大红礼盒装"),
    ("sku", "SKU-1002", "车间MES", "MES-JGLH-02", "L4坚果礼盒成品"),
    ("sku", "SKU-1005", "金蝶ERP", "KD-LH-005", "什锦年货组合礼盒"),
    ("material", "M-001", "金蝶ERP", "MAT-HT-001", "进口核桃仁原料"),
    ("material", "M-003", "金蝶ERP", "MAT-LH-BOX", "烫金礼盒彩箱"),
    ("line", "L4", "车间MES", "LINE-PACK-04", "华东礼盒自动化包装4线"),
]

DEFAULT_METRIC_CATALOG: list[tuple[str, str, str, str, str, str, str]] = [
    ("M_WAPE", "历史回测误差率 (WAPE)", "需求预测", "SUM(|实际销量 - 回测预测|) / SUM(|实际销量|) × 100%", "%", "sales_history,sku_model_selection", "需求计划员"),
    ("M_FVA", "预测增值 (FVA)", "需求预测", "朴素基线 WAPE - 含事件AI集成 WAPE（正值表示AI提准）", "pt", "sku_model_selection,forecast_versions", "需求计划员"),
    ("M_EFF_CAP", "产线有效产能", "产销协同", "可用工时(扣减计划停机与维护缓冲) × 净节拍(箱/小时)", "箱", "line_weekly_calendar,production_lines,downtime_events", "计划主管"),
    ("M_KITTING", "工单齐套率", "物料齐套", "齐套工单数 / 总工单数（在途仅当 ETA <= 交期 计入可用）", "%", "work_orders,bom_items,material_inventory", "采购/物控"),
    ("M_APS_OTD", "排程准时交付率 (OTD)", "智能排产", "预计完工日 <= 要求交期 的已排产工单数 / 总工单数 × 100%", "%", "work_orders,active_aps_schedule", "排程主管"),
    ("M_PLAN_ACHIEVE", "周计划达成率", "执行闭环", "SUM(实际完工量) / SUM(计划完工量) × 100%", "%", "execution_reports", "车间主任"),
]


def ensure_data_hub_seeded(conn: Any) -> None:
    ts = now_iso()
    for etype, iid, ext_sys, ext_code, ext_name in DEFAULT_MDM_MAPPINGS:
        mid = f"MDM-{etype[:3].upper()}-{uuid.uuid5(uuid.NAMESPACE_DNS, f'{etype}:{ext_sys}:{ext_code}').hex[:8].upper()}"
        conn.execute(
            """
            INSERT OR IGNORE INTO entity_id_mapping
            (mapping_id, entity_type, internal_id, external_system, external_code, external_name, confidence, updated_at)
            VALUES (?,?,?,?,?,?,1.0,?)
            """,
            (mid, etype, iid, ext_sys, ext_code, ext_name, ts),
        )
    for code, name, dom, formula, unit, tables, owner in DEFAULT_METRIC_CATALOG:
        conn.execute(
            """
            INSERT OR IGNORE INTO metric_catalog
            (metric_code, metric_name, domain, formula_text, unit, source_tables, owner_role, notes, updated_at)
            VALUES (?,?,?,?,?,?,?,'全平台统一语义口径',?)
            """,
            (code, name, dom, formula, unit, tables, owner, ts),
        )


def upsert_mdm_mapping(
    conn: Any,
    *,
    entity_type: str,
    internal_id: str,
    external_system: str,
    external_code: str,
    external_name: str = "",
) -> dict[str, Any]:
    ensure_data_hub_seeded(conn)
    ts = now_iso()
    mid = f"MDM-{uuid.uuid4().hex[:8].upper()}"
    conn.execute(
        """
        INSERT INTO entity_id_mapping
        (mapping_id, entity_type, internal_id, external_system, external_code, external_name, confidence, updated_at)
        VALUES (?,?,?,?,?,?,1.0,?)
        ON CONFLICT(entity_type, external_system, external_code) DO UPDATE SET
            internal_id = excluded.internal_id,
            external_name = excluded.external_name,
            updated_at = excluded.updated_at
        """,
        (mid, entity_type.strip().lower(), internal_id.strip().upper(), external_system.strip(), external_code.strip(), external_name.strip(), ts),
    )
    row = conn.execute(
        "SELECT * FROM entity_id_mapping WHERE entity_type=? AND external_system=? AND external_code=?",
        (entity_type.strip().lower(), external_system.strip(), external_code.strip()),
    ).fetchone()
    return dict(row) if row else {}


def get_data_hub_overview(conn: Any) -> dict[str, Any]:
    ensure_data_hub_seeded(conn)
    mappings = [dict(r) for r in conn.execute("SELECT * FROM entity_id_mapping ORDER BY entity_type, internal_id").fetchall()]
    metrics = [dict(r) for r in conn.execute("SELECT * FROM metric_catalog ORDER BY domain, metric_code").fetchall()]
    return {
        "mdm_mappings": mappings,
        "metric_catalog": metrics,
        "mdm_count": len(mappings),
        "metric_count": len(metrics),
    }
