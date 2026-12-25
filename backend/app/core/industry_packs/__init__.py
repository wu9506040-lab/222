"""v12.6 / WP-D6 可插拔行业包注册中心：从 JSON 文件动态加载内置行业包 + 支持运行时注册自定义行业包。

内置行业包目录：backend/app/core/industry_packs/*.json（fmcg_food / discrete_mfg / process_chem）。
自定义行业包持久化于 system_kv['v126_custom_industry_packs']，无需修改任何 Python 代码即可接入新行业。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from backend.app.db.connection import append_audit, now_iso

_PACK_DIR = Path(__file__).resolve().parent

CAPABILITY_CATALOG: list[dict[str, str]] = [
    {"key": "cap_transit_drp", "name": "DRP 真实在途与收货闭环", "domain": "库存与网络", "description": "调拨下发先扣调出仓现货并进入调入仓在途（带运输天数与 ETA），确认收货后才转可用现货。"},
    {"key": "cap_lot_lifecycle", "name": "批次生命周期与渠道准入", "domain": "库存与网络", "description": "按生产/入库批次管理剩余寿命（FEFO）及客户/渠道差异化准入门槛。"},
    {"key": "cap_release_gate", "name": "完工放行门禁（Release Gate）", "domain": "质量与交付", "description": "完工入库后自动叠加放行等待时长（质检/老化/批签发/固化），未放行批次不计入可发 ATP。"},
    {"key": "cap_soft_peg", "name": "接单临时预占防超卖（Soft-Peg）", "domain": "接单与承诺", "description": "销售评估接单可行性后可一键创建限时预占，实时扣减可用现货，防止多笔急单并发超卖。"},
    {"key": "cap_execution_loop", "name": "执行闭环与偏差归因记分卡", "domain": "排产与执行", "description": "在 APS 内嵌 MES 节拍自动校准与滚动重排入口，并在经营总览输出跨部门偏差归因记分卡。"},
    {"key": "cap_secondary_resources", "name": "CP-SAT 共享副资源联合约束", "domain": "排产求解器", "description": "在排产求解器中启用模具/治具/班组人力共享池（AddCumulative）约束，杜绝撞模撞人。"},
    {"key": "cap_periodic_reset", "name": "连续运行周期强制重置", "domain": "排产求解器", "description": "同产线连续运行达到阈值时长后自动插入维护/清洗重置窗（CIP/清模/钢网擦洗）。"},
    {"key": "cap_campaign_lot", "name": "最小连续批量与换产归集", "domain": "排产求解器", "description": "优先归集同属性工单并惩罚碎单频繁换型，平衡开机损耗与交期。"},
    {"key": "cap_allocation", "name": "缺货保供与客户配额 (Allocation)", "domain": "供需与承诺", "description": "旺季或紧产能缺货时，按渠道/客户优先级与保供比例自动分配 ATP 承诺量。"},
    {"key": "cap_multilevel_bom", "name": "多级 BOM 展算与替代料齐套", "domain": "排产与齐套", "description": "沿成品→半成品→原料多级展算并冲减半成品库存，主料缺口时自动匹配替代料。"},
]

_REQUIRED_PACK_KEYS = ("pack_id", "label", "default_uom", "default_capabilities", "terminology")


def _load_builtin_packs() -> dict[str, dict[str, Any]]:
    packs: dict[str, dict[str, Any]] = {}
    for fp in sorted(_PACK_DIR.glob("*.json")):
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("pack_id"):
                packs[str(data["pack_id"])] = data
        except Exception:
            continue
    return packs


INDUSTRY_PACKS: dict[str, dict[str, Any]] = _load_builtin_packs()

_KV_ACTIVE_PACK = "v126_active_industry_pack"
_KV_CAP_OVERRIDES = "v126_capability_overrides"
_KV_UOM_OVERRIDES = "v126_uom_overrides"
_KV_CUSTOM_INTEL = "v126_custom_intel_keywords"
_KV_CUSTOM_PACKS = "v126_custom_industry_packs"


def _kv_get(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    try:
        row = conn.execute("SELECT val FROM system_kv WHERE k = ?", (key,)).fetchone()
        if not row or not row["val"]:
            return default
        return json.loads(str(row["val"]))
    except Exception:
        return default


def _kv_set(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        """
        INSERT INTO system_kv (k, val, updated_at) VALUES (?, ?, ?)
        ON CONFLICT(k) DO UPDATE SET val = excluded.val, updated_at = excluded.updated_at
        """,
        (key, json.dumps(value, ensure_ascii=False), now_iso()),
    )


def get_all_packs(conn: sqlite3.Connection | None = None) -> dict[str, dict[str, Any]]:
    merged = dict(INDUSTRY_PACKS)
    if conn is not None:
        custom = _kv_get(conn, _KV_CUSTOM_PACKS, {})
        if isinstance(custom, dict):
            for pid, pdata in custom.items():
                if isinstance(pdata, dict) and pdata.get("pack_id"):
                    merged[str(pid)] = pdata
    return merged


def register_custom_industry_pack(
    conn: sqlite3.Connection,
    pack_dict: dict[str, Any],
    *,
    actor: str = "系统管理员",
) -> dict[str, Any]:
    """校验并注册自定义行业包 JSON（无需改任何代码即可接入第 4/N 个新行业）。"""
    if not isinstance(pack_dict, dict):
        raise ValueError("行业包定义必须是 JSON 对象")
    missing = [k for k in _REQUIRED_PACK_KEYS if not pack_dict.get(k)]
    if missing:
        raise ValueError(f"行业包缺少必填字段：{', '.join(missing)}")
    pid = str(pack_dict["pack_id"]).strip()
    normalized = dict(pack_dict)
    normalized["pack_id"] = pid
    normalized.setdefault("short_label", str(pack_dict["label"])[:8])
    normalized.setdefault("description", "")
    normalized.setdefault("calendar_profile", "generic")
    normalized.setdefault("has_shelf_life", True)
    normalized.setdefault("default_params", {})
    normalized.setdefault("pack_blueprint", {})
    normalized.setdefault("intel_queries", [])
    normalized.setdefault("intel_keywords", [])
    normalized.setdefault("ai_starter_prompts", {})
    normalized.setdefault("category_shelf_life_days", {})
    normalized.setdefault("material_shelf_life_days", {})
    normalized.setdefault("weather_category_rules", [])
    normalized.setdefault("default_routing_templates", {})
    normalized.setdefault("default_asym_changeovers", [])
    normalized.setdefault("event_category_keywords", {})
    normalized.setdefault("material_synonyms", [])
    normalized.setdefault("doc_rule_patterns", [])
    normalized.setdefault("default_holidays", [])

    custom = _kv_get(conn, _KV_CUSTOM_PACKS, {})
    if not isinstance(custom, dict):
        custom = {}
    custom[pid] = normalized
    _kv_set(conn, _KV_CUSTOM_PACKS, custom)
    append_audit(
        conn, actor=actor, action_type="注册自定义行业包", target_obj=pid,
        before_val="", after_val=str(normalized.get("label") or pid),
        approval_status="已生效", notes="WP-D6 动态行业包注册",
    )
    return {"registered": True, "pack_id": pid, "label": normalized["label"]}


def _infer_pack_from_enterprise(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute("SELECT industry_tpl FROM enterprise_config WHERE id = 1").fetchone()
        tpl = str(row["industry_tpl"] or "") if row else ""
    except Exception:
        tpl = ""
    all_packs = get_all_packs(conn)
    if tpl in all_packs:
        return tpl
    if any(k in tpl for k in ("电子", "离散", "汽配", "装配", "3C", "机械", "五金")):
        return "discrete_mfg"
    if any(k in tpl for k in ("化工", "流程", "注塑", "材料", "塑胶")):
        return "process_chem"
    return "fmcg_food" if "fmcg_food" in all_packs else next(iter(all_packs.keys()), "fmcg_food")


def get_active_pack_id(conn: sqlite3.Connection) -> str:
    saved = _kv_get(conn, _KV_ACTIVE_PACK)
    all_packs = get_all_packs(conn)
    if isinstance(saved, str) and saved in all_packs:
        return saved
    return _infer_pack_from_enterprise(conn)


def get_active_pack(conn: sqlite3.Connection) -> dict[str, Any]:
    all_packs = get_all_packs(conn)
    pid = get_active_pack_id(conn)
    if pid in all_packs:
        return all_packs[pid]
    return next(iter(all_packs.values()))


def get_platform_capabilities(conn: sqlite3.Connection) -> dict[str, Any]:
    """返回当前生效的行业包、全部 10 项能力开关、计量单位配置、术语词典与可选行业包列表。"""
    all_packs = get_all_packs(conn)
    pack_id = get_active_pack_id(conn)
    pack = all_packs[pack_id]
    cap_overrides = _kv_get(conn, _KV_CAP_OVERRIDES, {})
    uom_overrides = _kv_get(conn, _KV_UOM_OVERRIDES, {})
    custom_intel = _kv_get(conn, _KV_CUSTOM_INTEL, [])

    capabilities = dict(pack.get("default_capabilities") or {})
    if isinstance(cap_overrides, dict):
        for k, v in cap_overrides.items():
            if k in capabilities:
                capabilities[k] = bool(v)

    uom = dict(pack.get("default_uom") or {})
    if isinstance(uom_overrides, dict):
        for k in ("base_uom", "base_unit", "scale_uom", "scale_divisor", "rate_uom", "currency_symbol", "currency_scale_label", "currency_unit", "truck_uom_label"):
            if k in uom_overrides and uom_overrides[k] not in (None, ""):
                uom[k] = uom_overrides[k]
    if "base_unit" in uom and uom["base_unit"] and "base_uom" not in (uom_overrides or {}):
        uom["base_uom"] = uom["base_unit"]
    default_u = str(uom.get("base_uom") or "件")
    uom["base_unit"] = default_u
    uom.setdefault("rate_uom", f"{default_u}/h")
    uom.setdefault("currency_unit", uom.get("currency_scale_label", "万元"))

    catalog_enriched = [
        {"key": c["key"], "name": c["name"], "label": c["name"], "domain": c["domain"], "category": c["domain"], "description": c["description"]}
        for c in CAPABILITY_CATALOG
    ]
    terms = dict(pack.get("terminology") or {})
    return {
        "active_pack_id": pack_id,
        "has_shelf_life": bool(pack.get("has_shelf_life", True)),
        "active_pack": {
            "pack_id": pack_id,
            "name": pack["label"],
            "label": pack["label"],
            "short_label": pack.get("short_label", pack["label"]),
            "description": pack.get("description", ""),
            "base_unit": uom["base_unit"],
        },
        "pack_label": pack["label"],
        "pack_short_label": pack.get("short_label", pack["label"]),
        "pack_description": pack.get("description", ""),
        "base_unit": uom["base_unit"],
        "radar_title": f"行业情报雷达 · {pack['label']}",
        "radar_subtitle": terms.get("intel_radar_subtitle", ""),
        "calendar_profile": pack.get("calendar_profile", "generic"),
        "capabilities": capabilities,
        "capability_catalog": catalog_enriched,
        "uom": uom,
        "params": dict(pack.get("default_params") or {}),
        "pack_blueprint": dict(pack.get("pack_blueprint") or {}),
        "terminology": terms,
        "intel_queries": list(pack.get("intel_queries") or []),
        "intel_keywords": list(pack.get("intel_keywords") or []) + [str(x) for x in (custom_intel or []) if str(x).strip()],
        "custom_intel_keywords": [str(x) for x in (custom_intel or []) if str(x).strip()],
        "ai_starter_prompts": dict(pack.get("ai_starter_prompts") or {}),
        "available_packs": [
            {
                "pack_id": p["pack_id"],
                "name": p["label"],
                "label": p["label"],
                "short_label": p.get("short_label", p["label"]),
                "description": p.get("description", ""),
                "default_uom": p.get("default_uom", {}),
                "enabled_count": sum(1 for v in (p.get("default_capabilities") or {}).values() if v),
            }
            for p in all_packs.values()
        ],
    }


def is_capability_enabled(conn: sqlite3.Connection, cap_key: str) -> bool:
    return bool(get_platform_capabilities(conn)["capabilities"].get(cap_key, False))


def switch_industry_pack(
    conn: sqlite3.Connection,
    pack_id: str = "",
    *,
    actor: str = "系统管理员",
    reset_overrides: bool = True,
) -> dict[str, Any]:
    all_packs = get_all_packs(conn)
    if pack_id not in all_packs:
        raise ValueError(f"不支持的行业包：{pack_id}（可选：{', '.join(all_packs.keys())}）")
    prev_id = get_active_pack_id(conn)
    pack = all_packs[pack_id]
    _kv_set(conn, _KV_ACTIVE_PACK, pack_id)
    if reset_overrides:
        _kv_set(conn, _KV_CAP_OVERRIDES, {})
        _kv_set(conn, _KV_UOM_OVERRIDES, {})
    try:
        conn.execute(
            "UPDATE enterprise_config SET industry_tpl = ?, updated_at = ? WHERE id = 1",
            (pack["label"], now_iso()),
        )
    except Exception:
        pass
    append_audit(
        conn, actor=actor, action_type="切换行业配置包", target_obj=pack_id,
        before_val=prev_id, after_val=f"{pack_id} ({pack['label']})",
        approval_status="已生效", notes="热切换行业包并联动刷新能力开关、单位体系、术语词典与情报订阅",
    )
    return get_platform_capabilities(conn)


def update_platform_uom(
    conn: sqlite3.Connection,
    uom: dict[str, Any],
    *,
    actor: str = "系统管理员",
) -> dict[str, Any]:
    return update_platform_capabilities(conn, uom=uom, actor=actor)


def update_platform_capabilities(
    conn: sqlite3.Connection,
    *,
    capabilities: dict[str, bool] | None = None,
    uom: dict[str, Any] | None = None,
    custom_intel_keywords: list[str] | None = None,
    actor: str = "系统管理员",
) -> dict[str, Any]:
    if capabilities is not None:
        cur = _kv_get(conn, _KV_CAP_OVERRIDES, {})
        if not isinstance(cur, dict):
            cur = {}
        valid_keys = {c["key"] for c in CAPABILITY_CATALOG}
        for k, v in capabilities.items():
            if k in valid_keys:
                cur[k] = bool(v)
        _kv_set(conn, _KV_CAP_OVERRIDES, cur)

    if uom is not None:
        cur_u = _kv_get(conn, _KV_UOM_OVERRIDES, {})
        if not isinstance(cur_u, dict):
            cur_u = {}
        for k in ("base_uom", "base_unit", "scale_uom", "scale_divisor", "currency_symbol", "currency_scale_label", "truck_uom_label"):
            if k in uom and uom[k] not in (None, ""):
                cur_u[k] = uom[k]
        _kv_set(conn, _KV_UOM_OVERRIDES, cur_u)

    if custom_intel_keywords is not None:
        cleaned = [str(x).strip() for x in custom_intel_keywords if str(x).strip()][:30]
        _kv_set(conn, _KV_CUSTOM_INTEL, cleaned)

    append_audit(
        conn, actor=actor, action_type="更新可插拔能力配置", target_obj="platform_capabilities",
        before_val="", after_val=json.dumps({"capabilities": capabilities, "uom": uom}, ensure_ascii=False)[:240],
        approval_status="已生效", notes="运行时动态调整插件能力开关或计量单位配置",
    )
    return get_platform_capabilities(conn)
