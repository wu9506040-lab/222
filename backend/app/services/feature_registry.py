"""统一特征与约束配置中心（Feature & Constraint Registry, v14.21）。

对标 SAP IBP / SAP PP/DS Optimization Profile、Siemens Opcenter APS 与 o9 Driver Library：
- 将模具并发、冷库/暂存容积、技师池、物料齐套、换线/CIP、冻结期保护等排产要素抽离为可配置特征；
- 将促销、上新/铺货、大单/退单、缺货恢复、竞品/调价、外部天气等商业事件抽离为可配置需求特征；
- 支持按行业模板一键套用（食品快消标准版 / 冷链与礼盒严控版 / 轻量化极速排产），并真实驱动 APS 与共识引擎。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from backend.app.db.cache import bump_write_version


DEFAULT_FEATURES: list[dict[str, Any]] = [
    # ── 排产约束特征 (APS) ──
    {
        "feature_key": "aps_material_kitting",
        "name": "物料齐套约束",
        "domain": "aps_constraint",
        "category": "material",
        "scope": "L1_platform",
        "visibility": "common",
        "applies_to_nodes": ["kitting", "wo_schedule"],
        "enabled": True,
        "mode": "hard",
        "allowed_modes": ["hard", "monitor", "off"],
        "description": "按原料在库与在途齐套状态拦截缺料工单，保障车间开线不因缺料停机。",
        "applies_to": ["通用", "食品饮料", "礼盒"],
        "params": {"include_in_transit": True},
        "sort_order": 10,
    },
    {
        "feature_key": "aps_mold_tooling",
        "name": "模具与工装并发约束",
        "domain": "aps_constraint",
        "category": "resource",
        "scope": "L2_industry",
        "visibility": "common",
        "applies_to_nodes": ["wo_schedule", "capacity_bottleneck"],
        "enabled": True,
        "mode": "soft",
        "allowed_modes": ["hard", "soft", "monitor", "off"],
        "description": "作为排产特征接入精密模具/压模并发限制，避免跨线同槽撞模；关闭后引擎自动忽略模具约束。",
        "applies_to": ["礼盒", "糕点", "离散/注塑"],
        "params": {"penalty_weight": 10},
        "sort_order": 20,
    },
    {
        "feature_key": "aps_cold_storage",
        "name": "冷库与暂存容积约束",
        "domain": "aps_constraint",
        "category": "storage",
        "scope": "L2_industry",
        "visibility": "advanced",
        "applies_to_nodes": ["wo_schedule", "safety_stock"],
        "enabled": True,
        "mode": "monitor",
        "allowed_modes": ["hard", "soft", "monitor", "off"],
        "description": "将恒温冷库与礼盒待装暂存区容积作为特征纳入排产评估，支持超容预警或软/硬限产。",
        "applies_to": ["冷链", "饮料乳品", "礼盒"],
        "params": {"warn_pct": 85, "hard_cap_pct": 100},
        "sort_order": 30,
    },
    {
        "feature_key": "aps_skill_pool",
        "name": "关键技师与 CIP 认证池",
        "domain": "aps_constraint",
        "category": "resource",
        "scope": "L3_tenant",
        "visibility": "advanced",
        "applies_to_nodes": ["wo_schedule"],
        "enabled": False,
        "mode": "monitor",
        "allowed_modes": ["hard", "soft", "monitor", "off"],
        "description": "限制高级调机师与过敏原 CIP 验证员的同时并行作业条数，适合多线高精密换模工厂按需开启。",
        "applies_to": ["多线工厂", "过敏原深洗"],
        "params": {},
        "sort_order": 40,
    },
    {
        "feature_key": "aps_changeover_cip",
        "name": "换线与过敏原 CIP 聚团",
        "domain": "aps_constraint",
        "category": "policy",
        "scope": "L2_industry",
        "visibility": "common",
        "applies_to_nodes": ["wo_schedule", "capacity_bottleneck"],
        "enabled": True,
        "mode": "soft",
        "allowed_modes": ["soft", "monitor", "off"],
        "description": "优先同品类、同过敏原序列聚团排产，压缩换线与深度清洗工时损耗。",
        "applies_to": ["通用", "食品饮料"],
        "params": {"weight": 0.25},
        "sort_order": 50,
    },
    {
        "feature_key": "aps_wip_shelf_life",
        "name": "冻结区与半成品效期保护",
        "domain": "aps_constraint",
        "category": "policy",
        "scope": "L1_platform",
        "visibility": "common",
        "applies_to_nodes": ["wo_schedule", "safety_stock"],
        "enabled": True,
        "mode": "hard",
        "allowed_modes": ["hard", "monitor", "off"],
        "description": "锁定 D1–D3 近期冻结排程，减少车间频繁插单抖动并兼顾食品保质期底线。",
        "applies_to": ["通用", "食品饮料"],
        "params": {"freeze_days": 3},
        "sort_order": 60,
    },
    # ── 需求与商业事件特征 (Demand) ──
    {
        "feature_key": "evt_promo_campaign",
        "name": "促销与大促档期事件",
        "domain": "demand_feature",
        "category": "event",
        "scope": "L1_platform",
        "visibility": "common",
        "applies_to_nodes": ["demand_week", "forecast_factor"],
        "enabled": True,
        "mode": "active",
        "allowed_modes": ["active", "monitor", "off"],
        "description": "将已采纳的双12、年货节、直播加档等促销事件作为增量特征计入共识预测。",
        "applies_to": ["电商", "KA商超", "通用"],
        "params": {"event_types": ["促销"]},
        "sort_order": 110,
    },
    {
        "feature_key": "evt_new_product_launch",
        "name": "新品上新与渠道铺货事件",
        "domain": "demand_feature",
        "category": "event",
        "scope": "L2_industry",
        "visibility": "common",
        "applies_to_nodes": ["demand_week", "forecast_factor"],
        "enabled": True,
        "mode": "active",
        "allowed_modes": ["active", "monitor", "off"],
        "description": "将新品首批铺货与渠道拓展增量事件接入需求共识计算。",
        "applies_to": ["新品孵化", "全渠道"],
        "params": {"event_types": ["上新", "铺货"]},
        "sort_order": 120,
    },
    {
        "feature_key": "evt_big_order_cancel",
        "name": "大单增量与退单/停产事件",
        "domain": "demand_feature",
        "category": "event",
        "scope": "L1_platform",
        "visibility": "common",
        "applies_to_nodes": ["demand_week", "net_gap"],
        "enabled": True,
        "mode": "active",
        "allowed_modes": ["active", "monitor", "off"],
        "description": "捕获团购大单追加、客户退单及老品停产减量，实时联动产销平衡。",
        "applies_to": ["B2B团购", "礼盒", "通用"],
        "params": {"event_types": ["大单", "退单", "停产"]},
        "sort_order": 130,
    },
    {
        "feature_key": "evt_supply_stockout",
        "name": "缺货损耗与断货恢复事件",
        "domain": "demand_feature",
        "category": "event",
        "scope": "L2_industry",
        "visibility": "advanced",
        "applies_to_nodes": ["demand_week", "safety_stock"],
        "enabled": True,
        "mode": "active",
        "allowed_modes": ["active", "monitor", "off"],
        "description": "自动识别历史缺货压制与恢复补库脉冲，避免统计基线被历史断货误导。",
        "applies_to": ["通用", "高频快消"],
        "params": {"event_types": ["缺货", "缺货恢复"]},
        "sort_order": 140,
    },
    {
        "feature_key": "evt_competitor_price",
        "name": "竞品动态与调价冲击事件",
        "domain": "demand_feature",
        "category": "event",
        "scope": "L3_tenant",
        "visibility": "advanced",
        "applies_to_nodes": ["forecast_factor", "demand_week"],
        "enabled": False,
        "mode": "monitor",
        "allowed_modes": ["active", "monitor", "off"],
        "description": "跟踪竞品降价与自身调价带来的弹性波动；默认仅监控观察，开启后自动计入共识增量。",
        "applies_to": ["价格敏感品类", "饮料零食"],
        "params": {"event_types": ["竞品", "价格"]},
        "sort_order": 150,
    },
    {
        "feature_key": "evt_weather_signal",
        "name": "外部天气与气温异常特征",
        "domain": "demand_feature",
        "category": "event",
        "scope": "L3_tenant",
        "visibility": "common",
        "applies_to_nodes": ["forecast_factor", "demand_week"],
        "enabled": False,
        "mode": "off",
        "allowed_modes": ["active", "monitor", "off"],
        "description": "将极端高温/寒潮等天气信号作为外生特征接入饮料/冲调预测；默认关闭，需人工按需启用。",
        "applies_to": ["饮料", "冷饮", "冲调"],
        "params": {"event_types": ["天气", "季节"]},
        "sort_order": 160,
    },
]

EVENT_TYPE_TO_FEATURE: dict[str, str] = {}
for _f in DEFAULT_FEATURES:
    if _f["domain"] == "demand_feature":
        for _et in (_f.get("params") or {}).get("event_types") or []:
            EVENT_TYPE_TO_FEATURE[str(_et)] = str(_f["feature_key"])

FEATURE_PRESETS: list[dict[str, Any]] = [
    {
        "preset_key": "fmcg_standard",
        "name": "食品快消标准版",
        "tag": "推荐默认",
        "description": "物料齐套硬约束 + 模具软约束 + 冷库仅监控；促销/上新/大单/缺货事件开启，技师池与天气按需关闭。",
        "overrides": {
            "aps_material_kitting": (True, "hard"),
            "aps_mold_tooling": (True, "soft"),
            "aps_cold_storage": (True, "monitor"),
            "aps_skill_pool": (False, "monitor"),
            "aps_changeover_cip": (True, "soft"),
            "aps_wip_shelf_life": (True, "hard"),
            "evt_promo_campaign": (True, "active"),
            "evt_new_product_launch": (True, "active"),
            "evt_big_order_cancel": (True, "active"),
            "evt_supply_stockout": (True, "active"),
            "evt_competitor_price": (False, "monitor"),
            "evt_weather_signal": (False, "off"),
        },
    },
    {
        "preset_key": "cold_chain_strict",
        "name": "冷链与礼盒严控版",
        "tag": "全约束严控",
        "description": "模具、冷库容积、技师池与物料齐套全部开启硬约束，全量商业事件与天气特征接入。",
        "overrides": {
            "aps_material_kitting": (True, "hard"),
            "aps_mold_tooling": (True, "hard"),
            "aps_cold_storage": (True, "hard"),
            "aps_skill_pool": (True, "hard"),
            "aps_changeover_cip": (True, "soft"),
            "aps_wip_shelf_life": (True, "hard"),
            "evt_promo_campaign": (True, "active"),
            "evt_new_product_launch": (True, "active"),
            "evt_big_order_cancel": (True, "active"),
            "evt_supply_stockout": (True, "active"),
            "evt_competitor_price": (True, "active"),
            "evt_weather_signal": (True, "monitor"),
        },
    },
    {
        "preset_key": "lightweight_fast",
        "name": "轻量化极速排产",
        "tag": "中小厂起步",
        "description": "仅保留物料齐套硬约束、换线聚团及核心促销/大单事件；关闭模具、冷库、技师池、竞品与天气，排产最轻快。",
        "overrides": {
            "aps_material_kitting": (True, "hard"),
            "aps_mold_tooling": (False, "off"),
            "aps_cold_storage": (False, "off"),
            "aps_skill_pool": (False, "off"),
            "aps_changeover_cip": (True, "soft"),
            "aps_wip_shelf_life": (True, "hard"),
            "evt_promo_campaign": (True, "active"),
            "evt_new_product_launch": (False, "monitor"),
            "evt_big_order_cancel": (True, "active"),
            "evt_supply_stockout": (False, "monitor"),
            "evt_competitor_price": (False, "off"),
            "evt_weather_signal": (False, "off"),
        },
    },
]

MODE_LABELS: dict[str, str] = {
    "hard": "硬约束",
    "soft": "软约束",
    "monitor": "仅监控",
    "active": "生效计入",
    "off": "已关闭",
}


def ensure_feature_registry_table(conn: sqlite3.Connection) -> None:
    try:
        qrow = conn.execute("PRAGMA query_only").fetchone()
        if qrow is not None and int(qrow[0] or 0) == 1:
            return
    except Exception:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS planning_feature_registry (
            feature_key TEXT PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 1,
            mode TEXT NOT NULL DEFAULT 'soft',
            params_json TEXT NOT NULL DEFAULT '{}',
            updated_by TEXT NOT NULL DEFAULT '系统预置',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    existing = {
        str(r["feature_key"])
        for r in conn.execute("SELECT feature_key FROM planning_feature_registry").fetchall()
    }
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    inserted = False
    for f in DEFAULT_FEATURES:
        if f["feature_key"] not in existing:
            conn.execute(
                """
                INSERT INTO planning_feature_registry (feature_key, enabled, mode, params_json, updated_by, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    f["feature_key"],
                    1 if f["enabled"] else 0,
                    f["mode"],
                    json.dumps(f.get("params") or {}, ensure_ascii=False),
                    "系统预置",
                    now_str,
                ),
            )
            inserted = True
    if inserted:
        conn.commit()


def _live_impact_map(conn: sqlite3.Connection) -> dict[str, str]:
    impacts: dict[str, str] = {}
    try:
        mold_cnt = int(
            conn.execute("SELECT COUNT(*) FROM secondary_resources WHERE LOWER(res_type) = 'mold'").fetchone()[0]
        )
        mold_sku_cnt = int(
            conn.execute(
                """
                SELECT COUNT(DISTINCT sr.sku_id)
                FROM sku_secondary_requirements sr
                JOIN secondary_resources r ON r.res_id = sr.res_id
                WHERE LOWER(r.res_type) = 'mold'
                """
            ).fetchone()[0]
        )
        impacts["aps_mold_tooling"] = f"{mold_cnt} 套模具 · {mold_sku_cnt} 款关联 SKU"
    except Exception:
        impacts["aps_mold_tooling"] = "模具资源池"

    try:
        skill_cnt = int(
            conn.execute("SELECT COUNT(*) FROM secondary_resources WHERE LOWER(res_type) = 'skill'").fetchone()[0]
        )
        impacts["aps_skill_pool"] = f"{skill_cnt} 组认证技师池"
    except Exception:
        impacts["aps_skill_pool"] = "技师资源池"

    try:
        buf_cnt = int(conn.execute("SELECT COUNT(*) FROM storage_buffers").fetchone()[0])
        impacts["aps_cold_storage"] = f"{buf_cnt} 个冷库与暂存区"
    except Exception:
        impacts["aps_cold_storage"] = "冷库暂存区"

    try:
        mat_cnt = int(conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0])
        impacts["aps_material_kitting"] = f"监控 {mat_cnt} 种主辅料齐套"
    except Exception:
        impacts["aps_material_kitting"] = "原料齐套台账"

    impacts["aps_changeover_cip"] = "换线与 CIP 矩阵联动"
    impacts["aps_wip_shelf_life"] = "D1–D3 冻结区与效期底线"

    try:
        rows = conn.execute(
            "SELECT event_type, COUNT(*) AS cnt FROM demand_events WHERE status = '已采纳' GROUP BY event_type"
        ).fetchall()
        by_type = {str(r["event_type"]): int(r["cnt"]) for r in rows}
    except Exception:
        by_type = {}

    for f in DEFAULT_FEATURES:
        if f["domain"] == "demand_feature":
            ets = (f.get("params") or {}).get("event_types") or []
            cnt = sum(by_type.get(str(et), 0) for et in ets)
            impacts[f["feature_key"]] = f"{cnt} 条已采纳事件" if cnt > 0 else "当前 0 条已采纳事件"

    return impacts


def get_active_feature_flags(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """供 APS 与共识引擎快速读取的特征开关字典。"""
    ensure_feature_registry_table(conn)
    db_rows = {
        str(r["feature_key"]): dict(r)
        for r in conn.execute("SELECT * FROM planning_feature_registry").fetchall()
    }
    out: dict[str, dict[str, Any]] = {}
    for f in DEFAULT_FEATURES:
        fk = f["feature_key"]
        row = db_rows.get(fk)
        enabled = bool(row["enabled"]) if row is not None else bool(f["enabled"])
        mode = str(row["mode"]) if row is not None else str(f["mode"])
        if not enabled:
            effective_mode = "off"
        else:
            effective_mode = mode
        try:
            params = json.loads(row["params_json"]) if row and row.get("params_json") else dict(f.get("params") or {})
        except Exception:
            params = dict(f.get("params") or {})
        out[fk] = {
            "feature_key": fk,
            "name": f["name"],
            "domain": f["domain"],
            "category": f["category"],
            "scope": f.get("scope", "L2_industry"),
            "visibility": f.get("visibility", "common"),
            "applies_to_nodes": list(f.get("applies_to_nodes") or []),
            "enabled": enabled,
            "mode": mode,
            "effective_mode": effective_mode,
            "mode_label": MODE_LABELS.get(effective_mode, effective_mode),
            "params": params,
        }
    return out


def is_event_type_active(conn: sqlite3.Connection, event_type: str, flags: dict[str, dict[str, Any]] | None = None) -> bool:
    """判断某个 demand_events.event_type 是否在当前特征配置下生效计入共识。"""
    fk = EVENT_TYPE_TO_FEATURE.get(str(event_type or "").strip())
    if not fk:
        return True
    fmap = flags if flags is not None else get_active_feature_flags(conn)
    st = fmap.get(fk)
    if not st:
        return True
    return bool(st.get("enabled")) and str(st.get("effective_mode")) == "active"


def list_domain_feature_pills(conn: sqlite3.Connection, domain: str) -> list[dict[str, Any]]:
    """返回供 APS / Demand 页面顶部轻量消费的特征胶囊列表。"""
    flags = get_active_feature_flags(conn)
    impacts = _live_impact_map(conn)
    pills: list[dict[str, Any]] = []
    for f in DEFAULT_FEATURES:
        if f["domain"] != domain:
            continue
        fk = f["feature_key"]
        st = flags[fk]
        pills.append(
            {
                "feature_key": fk,
                "name": f["name"],
                "category": f["category"],
                "enabled": st["enabled"],
                "mode": st["mode"],
                "effective_mode": st["effective_mode"],
                "mode_label": st["mode_label"],
                "allowed_modes": f["allowed_modes"],
                "impact_summary": impacts.get(fk, ""),
            }
        )
    return pills


def get_feature_registry(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_feature_registry_table(conn)
    db_rows = {
        str(r["feature_key"]): dict(r)
        for r in conn.execute("SELECT * FROM planning_feature_registry").fetchall()
    }
    impacts = _live_impact_map(conn)
    features: list[dict[str, Any]] = []
    for f in sorted(DEFAULT_FEATURES, key=lambda x: int(x["sort_order"])):
        fk = f["feature_key"]
        row = db_rows.get(fk)
        enabled = bool(row["enabled"]) if row is not None else bool(f["enabled"])
        mode = str(row["mode"]) if row is not None else str(f["mode"])
        effective_mode = mode if enabled else "off"
        try:
            params = json.loads(row["params_json"]) if row and row.get("params_json") else dict(f.get("params") or {})
        except Exception:
            params = dict(f.get("params") or {})
        features.append(
            {
                "feature_key": fk,
                "name": f["name"],
                "domain": f["domain"],
                "category": f["category"],
                "scope": f.get("scope", "L2_industry"),
                "visibility": f.get("visibility", "common"),
                "applies_to_nodes": list(f.get("applies_to_nodes") or []),
                "enabled": enabled,
                "mode": mode,
                "effective_mode": effective_mode,
                "mode_label": MODE_LABELS.get(effective_mode, effective_mode),
                "allowed_modes": f["allowed_modes"],
                "description": f["description"],
                "applies_to": f["applies_to"],
                "params": params,
                "impact_summary": impacts.get(fk, ""),
                "updated_by": str(row["updated_by"]) if row else "系统预置",
                "updated_at": str(row["updated_at"]) if row else "",
            }
        )

    # 检测当前是否完全匹配某个预设模板
    active_preset = "custom"
    state_map = {x["feature_key"]: (bool(x["enabled"]), str(x["mode"])) for x in features}
    for p in FEATURE_PRESETS:
        if all(state_map.get(k) == v for k, v in p["overrides"].items()):
            active_preset = p["preset_key"]
            break

    aps_list = [x for x in features if x["domain"] == "aps_constraint"]
    dem_list = [x for x in features if x["domain"] == "demand_feature"]

    return {
        "features": features,
        "presets": [
            {
                "preset_key": p["preset_key"],
                "name": p["name"],
                "tag": p["tag"],
                "description": p["description"],
            }
            for p in FEATURE_PRESETS
        ],
        "active_preset": active_preset,
        "mode_labels": MODE_LABELS,
        "summary": {
            "aps_enabled": sum(1 for x in aps_list if x["enabled"] and x["mode"] != "off"),
            "aps_total": len(aps_list),
            "demand_enabled": sum(1 for x in dem_list if x["enabled"] and x["mode"] == "active"),
            "demand_total": len(dem_list),
        },
    }


def update_feature(
    conn: sqlite3.Connection,
    *,
    feature_key: str,
    enabled: bool | None = None,
    mode: str | None = None,
    params: dict[str, Any] | None = None,
    actor: str = "计划员",
) -> dict[str, Any]:
    ensure_feature_registry_table(conn)
    meta = next((f for f in DEFAULT_FEATURES if f["feature_key"] == feature_key), None)
    if not meta:
        raise ValueError(f"未知特征标识：{feature_key}")

    cur = conn.execute(
        "SELECT enabled, mode, params_json FROM planning_feature_registry WHERE feature_key = ?",
        (feature_key,),
    ).fetchone()
    cur_enabled = bool(cur["enabled"]) if cur else bool(meta["enabled"])
    cur_mode = str(cur["mode"]) if cur else str(meta["mode"])
    try:
        cur_params = json.loads(cur["params_json"]) if cur and cur["params_json"] else dict(meta.get("params") or {})
    except Exception:
        cur_params = dict(meta.get("params") or {})

    new_enabled = cur_enabled if enabled is None else bool(enabled)
    new_mode = cur_mode if mode is None else str(mode)
    if new_mode not in meta["allowed_modes"]:
        raise ValueError(f"特征 {feature_key} 不支持模式 {new_mode}（允许：{meta['allowed_modes']}）")
    if new_mode == "off":
        new_enabled = False
    elif enabled is True and new_mode == "off":
        new_mode = meta["allowed_modes"][0]
    elif enabled is True and cur_mode == "off" and mode is None:
        new_mode = meta["mode"] if meta["mode"] != "off" else meta["allowed_modes"][0]

    new_params = dict(cur_params)
    if isinstance(params, dict):
        new_params.update(params)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        UPDATE planning_feature_registry
        SET enabled = ?, mode = ?, params_json = ?, updated_by = ?, updated_at = ?
        WHERE feature_key = ?
        """,
        (
            1 if new_enabled else 0,
            new_mode,
            json.dumps(new_params, ensure_ascii=False),
            actor or "计划员",
            now_str,
            feature_key,
        ),
    )
    try:
        conn.execute(
            """
            INSERT INTO audit_logs (actor, action, target, detail, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                actor or "计划员",
                "feature_registry_update",
                feature_key,
                f"{meta['name']} -> enabled={new_enabled}, mode={new_mode}",
                now_str,
            ),
        )
    except Exception:
        pass
    bump_write_version(conn)
    conn.commit()
    return get_feature_registry(conn)


def _hours_between_hhmm(start_hhmm: str, end_hhmm: str, default: float = 12.0) -> float:
    try:
        sh, sm = [int(x) for x in str(start_hhmm).strip().split(":")[:2]]
        eh, em = [int(x) for x in str(end_hhmm).strip().split(":")[:2]]
        diff = (eh * 60 + em - (sh * 60 + sm)) / 60.0
        if diff <= 0:
            diff += 24.0
        return round(max(4.0, min(24.0, diff)), 2)
    except Exception:
        return default


def get_effective_constraints(conn: sqlite3.Connection, factory: str = "all") -> dict[str, Any]:
    """统一有效约束视图（单一数据源）：聚合 planning_policy + feature_registry + 换线矩阵 + 渠道效期红线。"""
    from backend.app.services import planning_policy

    pol = dict(planning_policy.get_shared_policy(conn).get("policy") or {})
    flags = get_active_feature_flags(conn)
    shift_start = str(pol.get("shift_start_hhmm") or "08:00")
    shift_end = str(pol.get("shift_end_hhmm") or "20:00")
    shift_hours = _hours_between_hhmm(shift_start, shift_end, default=float(pol.get("default_shift_hours") or 12.0))
    freeze_params = (flags.get("aps_wip_shelf_life") or {}).get("params") or {}
    freeze_days = int(pol.get("freeze_days", freeze_params.get("freeze_days", 3)))

    changeover_rows: list[dict[str, Any]] = []
    try:
        changeover_rows = [dict(r) for r in conn.execute("SELECT * FROM changeover_matrix ORDER BY id").fetchall()]
    except Exception:
        changeover_rows = []

    channel_rules: list[dict[str, Any]] = []
    try:
        channel_rules = [dict(r) for r in conn.execute("SELECT * FROM channel_shelf_life_rules ORDER BY channel").fetchall()]
    except Exception:
        channel_rules = [
            {"channel": "商超/KA", "min_remaining_pct": int(pol.get("channel_shelf_life_ka_pct", 67))},
            {"channel": "电商", "min_remaining_pct": int(pol.get("channel_shelf_life_ecom_pct", 50))},
            {"channel": "特通/清仓", "min_remaining_pct": int(pol.get("channel_shelf_life_clearance_pct", 33))},
        ]

    lines_summary: list[dict[str, Any]] = []
    try:
        where = "" if (factory or "all") == "all" else "WHERE factory_code = ?"
        params: tuple[Any, ...] = () if (factory or "all") == "all" else (factory,)
        lines_summary = [
            dict(r)
            for r in conn.execute(
                f"SELECT line_code, line_name, factory_code, shift_hours, shift_pattern FROM production_lines {where} ORDER BY line_code",
                params,
            ).fetchall()
        ]
    except Exception:
        pass

    return {
        "factory": factory or "all",
        "shift": {
            "start_hhmm": shift_start,
            "end_hhmm": shift_end,
            "hours_per_day": shift_hours,
            "work_days_per_week": int(pol.get("work_days_per_week", 6)),
            "daily_overtime_cap_hours": float(pol.get("daily_overtime_cap_hours", pol.get("overtime_hours_cap", 2.0))),
            "allow_weekend_overtime": bool(pol.get("allow_weekend_overtime", False)),
            "lines": lines_summary,
        },
        "freeze_zone": {
            "enabled": bool((flags.get("aps_wip_shelf_life") or {}).get("enabled", True)),
            "freeze_days": freeze_days,
            "freeze_mode": str(pol.get("freeze_mode") or "hybrid"),
            "unlock_roles": [r.strip() for r in str(pol.get("freeze_unlock_roles") or "管理层,排程主管").split(",") if r.strip()],
        },
        "prebuild": {
            "peak_prebuild_weeks": int(pol.get("peak_prebuild_weeks", 6)),
            "peak_prebuild_uplift_pct": float(pol.get("peak_prebuild_uplift_pct", 15.0)),
        },
        "changeover": {
            "mode": str(pol.get("changeover_mode") or "allergen_cip"),
            "light_min": float(pol.get("changeover_light_min", pol.get("standard_changeover_minutes", 15.0))),
            "cip_deep_clean_min": float(pol.get("cip_deep_clean_min", pol.get("allergen_cip_minutes", 45.0))),
            "downtime_cost_per_hour": float(pol.get("changeover_downtime_cost_per_hour", 380.0)),
            "matrix": changeover_rows,
        },
        "shelf_life": {
            "enabled": bool(pol.get("enable_shelf_life_control", True)),
            "soft_penalty_weight": int(pol.get("aps_shelf_life_soft_penalty", 5000)),
            "near_expiry_warn_days": int(pol.get("near_expiry_warn_days", 30)),
            "near_expiry_critical_days": int(pol.get("near_expiry_critical_days", 15)),
            "in_transit_buffer_days_ambient": int(pol.get("in_transit_buffer_days_ambient", 1)),
            "in_transit_buffer_days_cold": int(pol.get("in_transit_buffer_days_cold", 2)),
            "in_transit_buffer_days_qms": int(pol.get("in_transit_buffer_days_qms", 2)),
            "channel_rules": channel_rules,
        },
        "lot_and_tou": {
            "moq_cases": int(pol.get("moq_cases", 200)),
            "lot_multiple_cases": int(pol.get("lot_multiple_cases", 50)),
            "process_scrap_pct": float(pol.get("process_scrap_pct", 2.0)),
            "overtime_cost_per_hour": float(pol.get("overtime_cost_per_hour", 1240.0)),
        },
        "signals": {
            "weather_temp_delta_trigger_c": float(pol.get("weather_temp_delta_trigger_c", 3.0)),
            "factor_backtest_min_wape_gain_pct": float(pol.get("factor_backtest_min_wape_gain_pct", 0.5)),
            "factor_backtest_window_weeks": int(pol.get("factor_backtest_window_weeks", 8)),
        },
        "governance": {
            "role_mask_financial_for_scheduler": bool(pol.get("role_mask_financial_for_scheduler", False)),
            "ai_allow_draft_branch": bool(pol.get("ai_allow_draft_branch", True)),
            "default_display_unit": str(pol.get("default_display_unit") or "万箱"),
        },
        "feature_flags": flags,
    }


def apply_feature_preset(
    conn: sqlite3.Connection,
    *,
    preset_key: str,
    actor: str = "管理员",
) -> dict[str, Any]:
    ensure_feature_registry_table(conn)
    preset = next((p for p in FEATURE_PRESETS if p["preset_key"] == preset_key), None)
    if not preset:
        raise ValueError(f"未知行业特征模板：{preset_key}")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for fk, (en, md) in preset["overrides"].items():
        conn.execute(
            """
            UPDATE planning_feature_registry
            SET enabled = ?, mode = ?, updated_by = ?, updated_at = ?
            WHERE feature_key = ?
            """,
            (1 if en else 0, md, actor or "管理员", now_str, fk),
        )
    try:
        conn.execute(
            """
            INSERT INTO audit_logs (actor, action, target, detail, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                actor or "管理员",
                "feature_preset_apply",
                preset_key,
                f"套用行业特征模板：{preset['name']}",
                now_str,
            ),
        )
    except Exception:
        pass
    bump_write_version(conn)
    conn.commit()
    return get_feature_registry(conn)


def _hours_between_hhmm(start_hhmm: str, end_hhmm: str, default: float = 12.0) -> float:
    try:
        sh, sm = [int(x) for x in str(start_hhmm).strip().split(":")[:2]]
        eh, em = [int(x) for x in str(end_hhmm).strip().split(":")[:2]]
        diff = (eh * 60 + em - (sh * 60 + sm)) / 60.0
        if diff <= 0:
            diff += 24.0
        return round(max(4.0, min(24.0, diff)), 2)
    except Exception:
        return default


def get_effective_constraints(conn: sqlite3.Connection, factory: str = "all") -> dict[str, Any]:
    """统一有效约束视图（单一数据源）：聚合 planning_policy + feature_registry + 换线矩阵 + 渠道效期红线。"""
    from backend.app.services import planning_policy

    pol = dict(planning_policy.get_shared_policy(conn).get("policy") or {})
    flags = get_active_feature_flags(conn)
    shift_start = str(pol.get("shift_start_hhmm") or "08:00")
    shift_end = str(pol.get("shift_end_hhmm") or "20:00")
    shift_hours = _hours_between_hhmm(shift_start, shift_end, default=float(pol.get("default_shift_hours") or 12.0))
    freeze_params = (flags.get("aps_wip_shelf_life") or {}).get("params") or {}
    freeze_days = int(pol.get("freeze_days", freeze_params.get("freeze_days", 3)))

    changeover_rows: list[dict[str, Any]] = []
    try:
        changeover_rows = [dict(r) for r in conn.execute("SELECT * FROM changeover_matrix ORDER BY id").fetchall()]
    except Exception:
        changeover_rows = []

    channel_rules: list[dict[str, Any]] = []
    try:
        channel_rules = [dict(r) for r in conn.execute("SELECT * FROM channel_shelf_life_rules ORDER BY channel").fetchall()]
    except Exception:
        channel_rules = [
            {"channel": "商超/KA", "min_remaining_pct": int(pol.get("channel_shelf_life_ka_pct", 67))},
            {"channel": "电商", "min_remaining_pct": int(pol.get("channel_shelf_life_ecom_pct", 50))},
            {"channel": "特通/清仓", "min_remaining_pct": int(pol.get("channel_shelf_life_clearance_pct", 33))},
        ]

    lines_summary: list[dict[str, Any]] = []
    try:
        where = "" if (factory or "all") == "all" else "WHERE factory_code = ?"
        params: tuple[Any, ...] = () if (factory or "all") == "all" else (factory,)
        lines_summary = [
            dict(r)
            for r in conn.execute(
                f"SELECT line_code, line_name, factory_code, shift_hours, shift_pattern FROM production_lines {where} ORDER BY line_code",
                params,
            ).fetchall()
        ]
    except Exception:
        pass

    return {
        "factory": factory or "all",
        "shift": {
            "start_hhmm": shift_start,
            "end_hhmm": shift_end,
            "hours_per_day": shift_hours,
            "work_days_per_week": int(pol.get("work_days_per_week", 6)),
            "daily_overtime_cap_hours": float(pol.get("daily_overtime_cap_hours", pol.get("overtime_hours_cap", 2.0))),
            "allow_weekend_overtime": bool(pol.get("allow_weekend_overtime", False)),
            "lines": lines_summary,
        },
        "freeze_zone": {
            "enabled": bool((flags.get("aps_wip_shelf_life") or {}).get("enabled", True)),
            "freeze_days": freeze_days,
            "freeze_mode": str(pol.get("freeze_mode") or "hybrid"),
            "unlock_roles": [r.strip() for r in str(pol.get("freeze_unlock_roles") or "管理层,排程主管").split(",") if r.strip()],
        },
        "prebuild": {
            "peak_prebuild_weeks": int(pol.get("peak_prebuild_weeks", 6)),
            "peak_prebuild_uplift_pct": float(pol.get("peak_prebuild_uplift_pct", 15.0)),
        },
        "changeover": {
            "mode": str(pol.get("changeover_mode") or "allergen_cip"),
            "light_min": float(pol.get("changeover_light_min", pol.get("standard_changeover_minutes", 15.0))),
            "cip_deep_clean_min": float(pol.get("cip_deep_clean_min", pol.get("allergen_cip_minutes", 45.0))),
            "downtime_cost_per_hour": float(pol.get("changeover_downtime_cost_per_hour", 380.0)),
            "matrix": changeover_rows,
        },
        "shelf_life": {
            "enabled": bool(pol.get("enable_shelf_life_control", True)),
            "soft_penalty_weight": int(pol.get("aps_shelf_life_soft_penalty", 5000)),
            "near_expiry_warn_days": int(pol.get("near_expiry_warn_days", 30)),
            "near_expiry_critical_days": int(pol.get("near_expiry_critical_days", 15)),
            "in_transit_buffer_days_ambient": int(pol.get("in_transit_buffer_days_ambient", 1)),
            "in_transit_buffer_days_cold": int(pol.get("in_transit_buffer_days_cold", 2)),
            "in_transit_buffer_days_qms": int(pol.get("in_transit_buffer_days_qms", 2)),
            "channel_rules": channel_rules,
        },
        "lot_and_tou": {
            "moq_cases": int(pol.get("moq_cases", 200)),
            "lot_multiple_cases": int(pol.get("lot_multiple_cases", 50)),
            "process_scrap_pct": float(pol.get("process_scrap_pct", 2.0)),
            "overtime_cost_per_hour": float(pol.get("overtime_cost_per_hour", 1240.0)),
        },
        "signals": {
            "weather_temp_delta_trigger_c": float(pol.get("weather_temp_delta_trigger_c", 3.0)),
            "factor_backtest_min_wape_gain_pct": float(pol.get("factor_backtest_min_wape_gain_pct", 0.5)),
            "factor_backtest_window_weeks": int(pol.get("factor_backtest_window_weeks", 8)),
        },
        "governance": {
            "role_mask_financial_for_scheduler": bool(pol.get("role_mask_financial_for_scheduler", False)),
            "ai_allow_draft_branch": bool(pol.get("ai_allow_draft_branch", True)),
            "default_display_unit": str(pol.get("default_display_unit") or "万箱"),
        },
        "feature_flags": flags,
    }
