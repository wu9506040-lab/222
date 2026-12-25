"""C5 / WP-D4: 6 步 AI 融合开账向导 — 资料识别、行业包/单位换算推荐、进度续填与上线健康检查。"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from backend.app.core import industry_packs
from backend.app.db.connection import append_audit, get_as_of_date, now_iso
from backend.app.services import (
    aps_orchestrator,
    autonomy_and_docs,
    cleaning_orchestrator,
    demand_orchestrator,
    factor_studio,
    ingestion,
)

_PROGRESS_KV_KEY = "onboarding_wizard_progress"

_HEADER_ALIAS_RULES: dict[str, list[str]] = {
    "sku_id": ["存货编码", "料号", "商品编码", "产品编码", "货号", "sku_id", "sku"],
    "sku_name": ["品名规格", "存货名称", "商品名称", "产品名称", "品名", "sku_name"],
    "unit": ["核算单位", "计量单位", "单位", "unit"],
    "main_line": ["默认产线", "机台", "主产线", "产线", "line_code", "main_line"],
    "factory_code": ["发货工厂", "所属工厂", "工厂编码", "工厂", "factory_code"],
    "unit_price": ["销售单价", "含税单价", "出厂价", "单价", "unit_price", "price"],
    "unit_cost": ["单位成本", "标准成本", "成本", "unit_cost", "cost"],
    "shelf_life_days": ["保质期(天)", "保质期天", "保质期", "shelf_life_days"],
    "category": ["品类", "大类", "类别", "category"],
}


def _load_progress(conn: sqlite3.Connection) -> dict[str, Any]:
    try:
        row = conn.execute("SELECT val FROM system_kv WHERE k = ?", (_PROGRESS_KV_KEY,)).fetchone()
        if row and row["val"]:
            parsed = json.loads(str(row["val"]))
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        pass
    return {"current_step": 1, "completed_steps": [], "answers": {}}


def _save_progress(conn: sqlite3.Connection, progress: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO system_kv (k, val, updated_at) VALUES (?, ?, ?)
        ON CONFLICT(k) DO UPDATE SET val = excluded.val, updated_at = excluded.updated_at
        """,
        (_PROGRESS_KV_KEY, json.dumps(progress, ensure_ascii=False), now_iso()),
    )


def get_onboarding_wizard_state(conn: sqlite3.Connection) -> dict[str, Any]:
    readiness = ingestion.get_data_readiness(conn)
    ent = conn.execute("SELECT enterprise_name, industry_tpl, planning_mode, as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    pol = autonomy_and_docs.get_autonomy_policy(conn)
    caps = industry_packs.get_platform_capabilities(conn)
    progress = _load_progress(conn)
    return {
        "enterprise_name": str(ent["enterprise_name"] or "") if ent else "",
        "industry_tpl": str(ent["industry_tpl"] or "") if ent else "",
        "industry_pack_id": str(caps.get("active_pack_id") or ""),
        "as_of_date": get_as_of_date(conn),
        "autonomy_mode": pol["autonomy_mode"],
        "readiness_score": readiness.get("overall_score", 0),
        "progress": progress,
        "available_packs": [
            {"pack_id": p["pack_id"], "label": p["label"], "short_label": p["short_label"], "description": p["description"]}
            for p in caps.get("available_packs", [])
        ],
        "steps": [
            {"step": 1, "key": "enterprise_profile", "title": "企业档案与 AI 资料识别", "question": "填写企业名称、基准日，或粘贴制度/表头让 AI 推荐行业包与单位规则"},
            {"step": 2, "key": "organization", "title": "组织架构（工厂/仓/渠道/产线）", "question": "配置真实工厂、仓库、渠道与产线（禁止隐式兜底）"},
            {"step": 3, "key": "master_data", "title": "主数据（SKU/物料/BOM/单位换算）", "question": "录入或批量导入商品、物料、BOM 及单位换算关系"},
            {"step": 4, "key": "opening_balances", "title": "期初库存与历史销量", "question": "导入期初库存快照与历史周度销量数据"},
            {"step": 5, "key": "policy_calendar", "title": "行业参数与日历策略", "question": "确认换型清洗、加班上限、退货口径及自治模式"},
            {"step": 6, "key": "health_check", "title": "上线健康检查与启用", "question": "校验红线阻断项全部通过后正式启用账套"},
        ],
    }


def analyze_onboarding_materials(
    conn: sqlite3.Connection,
    *,
    policy_text: str = "",
    sample_headers: list[str] | None = None,
    sample_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """根据用户粘贴的企业制度、表头及样例行，智能推荐行业包、字段映射、单位换算与核心策略。"""
    text = (policy_text or "").strip()
    headers = [str(h).strip() for h in (sample_headers or []) if str(h).strip()]
    rows = list(sample_rows or [])
    if not headers and rows:
        headers = [str(k).strip() for k in rows[0].keys()]

    # 1. 推荐行业包
    rec_pack = "fmcg_food"
    rationale = "未检测到明显细分行业特征，默认推荐快消行业模板，可随时切换"
    low = text.lower()
    if any(k in text for k in ("五金", "冲压", "装配", "机械", "汽配", "电子", "SMT", "模具", "无保质期", "按件")) or "pcs" in low:
        rec_pack = "discrete_mfg"
        rationale = "识别到冲压/装配/按件/无保质期或 PCS 特征，推荐「通用离散制造」行业包"
    elif any(k in text for k in ("化工", "反应釜", "树脂", "涂料", "注塑", "洗釜", "吨位", "母粒")):
        rec_pack = "process_chem"
        rationale = "识别到反应釜/洗釜/吨位/注塑特征，推荐「流程化工 / 注塑成型」行业包"
    elif any(k in text for k in ("饮品", "食品", "保质期", "CIP", "商超", "奶", "糖", "烘焙", "坚果")):
        rec_pack = "fmcg_food"
        rationale = "识别到保质期/CIP 清洗/商超允收期特征，推荐「食品饮料快消」行业包"

    # 2. 表头语义映射
    header_mapping: dict[str, str] = {}
    for h in headers:
        hl = h.lower()
        for target, aliases in _HEADER_ALIAS_RULES.items():
            if any(a.lower() == hl or a.lower() in hl for a in aliases):
                header_mapping[h] = target
                break

    # 3. 提取单位换算建议
    base_uom = "件" if rec_pack == "discrete_mfg" else ("吨" if rec_pack == "process_chem" else "箱")
    suggested_conversions = ingestion.suggest_unit_conversions_from_names(rows, base_uom=base_uom)

    # 4. 提取业务规则
    extracted_rules: dict[str, Any] = {}
    notes: list[str] = []
    if re.search(r"无保质期", text):
        extracted_rules["has_shelf_life"] = False
        notes.append("无保质期管理（shelf_life_days 允许留空/NULL）")
    sl_m = re.search(r"商超[^。\n]{0,16}?(\d{1,2})\s*%", text)
    if sl_m:
        extracted_rules["ka_shelf_life_ratio"] = round(int(sl_m.group(1)) / 100.0, 2)
        notes.append(f"商超允收期下限：{sl_m.group(1)}%")
    ec_m = re.search(r"电商[^。\n]{0,16}?(\d{1,2})\s*%", text)
    if ec_m:
        extracted_rules["ecom_shelf_life_ratio"] = round(int(ec_m.group(1)) / 100.0, 2)
        notes.append(f"电商允收期下限：{ec_m.group(1)}%")
    cip_m = re.search(r"(\d+)\s*分钟[^\n。]{0,8}(?:CIP|清洗|调机|换模)", text, re.I)
    if cip_m:
        extracted_rules["cip_minutes"] = int(cip_m.group(1))
        notes.append(f"换型/清洗时长：{cip_m.group(1)} 分钟")
    elif re.search(r"不需要[^\n。]{0,6}CIP", text, re.I):
        extracted_rules["cip_minutes"] = 0
        notes.append("关闭食品 CIP 清洗")
    ot_m = re.search(r"加班\s*(\d+(?:\.\d+)?)\s*小时", text)
    if ot_m:
        extracted_rules["daily_ot_cap_h"] = float(ot_m.group(1))
        notes.append(f"每日加班上限：{ot_m.group(1)} 小时")
    if re.search(r"(?:不开放|禁止)周末加班", text):
        extracted_rules["allow_weekend_ot"] = False
        notes.append("禁止周末加班")

    # 可选输出动态行业包 JSON 草稿（支持 AI / 离线零代码新建任意新行业）
    industry_pack_draft = {
        "pack_id": rec_pack,
        "label": "通用离散 / 精密制造" if rec_pack == "discrete_mfg" else ("流程化工 / 注塑成型" if rec_pack == "process_chem" else "食品饮料快消"),
        "has_shelf_life": extracted_rules.get("has_shelf_life", rec_pack != "discrete_mfg"),
        "default_uom": {"base_uom": base_uom, "base_unit": base_uom, "scale_uom": f"万{base_uom}", "scale_divisor": 10000, "currency_symbol": "¥", "currency_scale_label": "万元"},
        "default_capabilities": {"cap_transit_drp": True, "cap_lot_lifecycle": extracted_rules.get("has_shelf_life", rec_pack != "discrete_mfg"), "cap_release_gate": True, "cap_soft_peg": True, "cap_execution_loop": True, "cap_secondary_resources": True, "cap_periodic_reset": int(extracted_rules.get("cip_minutes", 0)) > 0, "cap_campaign_lot": True, "cap_allocation": True, "cap_multilevel_bom": True},
        "terminology": {"periodic_reset": "CIP 清洗" if rec_pack == "fmcg_food" else "换模/校准", "release_gate": "质检放行", "shelf_life_label": "保质期" if rec_pack != "discrete_mfg" else "库龄"},
    }

    return {
        "recommended_pack_id": rec_pack,
        "recommended_base_uom": base_uom,
        "rationale": rationale,
        "header_mapping": header_mapping,
        "suggested_unit_conversions": suggested_conversions,
        "extracted_rules": extracted_rules,
        "rule_notes": notes,
        "industry_pack_draft": industry_pack_draft,
    }


def get_onboarding_health_check(conn: sqlite3.Connection) -> dict[str, Any]:
    """第 6 步上线健康检查：校验企业档案、组织、产线、SKU、销量/期初是否完备。"""
    def _cnt(tbl: str) -> int:
        try:
            row = conn.execute(f"SELECT COUNT(*) AS c FROM {tbl}").fetchone()
            return int(row["c"] or 0) if row else 0
        except Exception:
            return 0

    ent = conn.execute("SELECT enterprise_name, as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    ent_name = str(ent["enterprise_name"] or "").strip() if ent else ""
    as_of = str(ent["as_of_date"] or "").strip() if ent else ""

    checks = [
        {"key": "enterprise", "label": "企业档案与基准日", "ok": bool(ent_name and as_of), "count": 1 if (ent_name and as_of) else 0, "blocking": True, "jump_step": 1, "fix_hint": "请填写企业名称与计划基准日"},
        {"key": "factories", "label": "工厂主数据", "ok": _cnt("factories") >= 1, "count": _cnt("factories"), "blocking": True, "jump_step": 2, "fix_hint": "至少创建 1 个工厂"},
        {"key": "warehouses", "label": "仓库主数据", "ok": _cnt("warehouses") >= 1, "count": _cnt("warehouses"), "blocking": True, "jump_step": 2, "fix_hint": "至少创建 1 个仓库"},
        {"key": "production_lines", "label": "产线主数据", "ok": _cnt("production_lines") >= 1, "count": _cnt("production_lines"), "blocking": True, "jump_step": 2, "fix_hint": "至少创建 1 条产线"},
        {"key": "skus", "label": "SKU 主数据", "ok": _cnt("skus") >= 1, "count": _cnt("skus"), "blocking": True, "jump_step": 3, "fix_hint": "至少录入或导入 1 个 SKU"},
        {"key": "sales_history", "label": "历史销量数据", "ok": _cnt("sales_history") >= 1, "count": _cnt("sales_history"), "blocking": True, "jump_step": 4, "fix_hint": "请导入历史销量记录"},
        {"key": "materials", "label": "物料主数据（建议）", "ok": _cnt("materials") >= 1, "count": _cnt("materials"), "blocking": False, "jump_step": 3, "fix_hint": "建议维护物料与 BOM 以启用齐套校验"},
        {"key": "bom_items", "label": "BOM 物料清单（建议）", "ok": _cnt("bom_items") >= 1, "count": _cnt("bom_items"), "blocking": False, "jump_step": 3, "fix_hint": "建议维护 BOM 关系"},
    ]
    blockers = [c for c in checks if c["blocking"] and not c["ok"]]
    ready = len(blockers) == 0
    return {
        "ready": ready,
        "score": round(sum(1 for c in checks if c["ok"]) / len(checks) * 100.0, 1),
        "blocker_count": len(blockers),
        "blockers": blockers,
        "checks": checks,
    }


def apply_onboarding_answers(
    conn: sqlite3.Connection,
    *,
    enterprise_name: str = "",
    as_of_date: str = "",
    industry_pack_id: str = "",
    industry: str = "",
    base_uom: str = "",
    box_ratio: int = 1,
    cip_minutes: int = 0,
    daily_ot_cap_h: float = 2.0,
    return_mode: str = "flag_isolate",
    autonomy_mode: str = "exception_auto",
    run_initial_plan: bool = False,
    current_step: int = 6,
    actor: str = "AI实施顾问",
) -> dict[str, Any]:
    """根据开账向导答案一键配置企业档案、行业包、算子规则与自治策略，并持久化可恢复进度。"""
    cleaning_orchestrator.ensure_cleaning_seeded(conn)
    factor_studio.ensure_factor_studio_seeded(conn)
    demand_orchestrator.ensure_demand_orchestration_seeded(conn)
    aps_orchestrator.ensure_aps_orchestration_seeded(conn)

    applied_items: list[str] = []
    pack_id = industry_pack_id.strip()
    if not pack_id:
        if any(k in industry for k in ("B2B", "工业", "离散", "五金", "电子")):
            pack_id = "discrete_mfg"
        elif any(k in industry for k in ("化工", "流程", "注塑")):
            pack_id = "process_chem"
        else:
            pack_id = "fmcg_food"

    try:
        industry_packs.switch_industry_pack(conn, pack_id, actor=actor)
        applied_items.append(f"行业包已切换为：{pack_id}")
    except ValueError:
        pass

    if base_uom.strip():
        industry_packs.update_platform_uom(conn, {"base_uom": base_uom.strip(), "base_unit": base_uom.strip()}, actor=actor)
        applied_items.append(f"基准计量单位设为：{base_uom.strip()}")

    eff_date = as_of_date.strip()[:10]
    if enterprise_name.strip() or eff_date:
        conn.execute(
            """
            INSERT INTO enterprise_config (id, enterprise_name, industry_tpl, as_of_date, updated_at)
            VALUES (1, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                enterprise_name = CASE WHEN excluded.enterprise_name != '' THEN excluded.enterprise_name ELSE enterprise_config.enterprise_name END,
                industry_tpl = excluded.industry_tpl,
                as_of_date = CASE WHEN excluded.as_of_date != '' THEN excluded.as_of_date ELSE enterprise_config.as_of_date END,
                updated_at = excluded.updated_at
            """,
            (enterprise_name.strip(), pack_id, eff_date, now_iso()),
        )
        if enterprise_name.strip():
            applied_items.append(f"企业名称更新为「{enterprise_name.strip()}」")
        if eff_date:
            applied_items.append(f"计划基准日设为 {eff_date}")

    is_discrete = pack_id == "discrete_mfg"
    is_ecom = "电商" in industry

    cleaning_orchestrator.update_cleaning_operator(
        conn, op_id="cop_03_unit_convert", is_enabled=box_ratio > 1,
        params={"unit_map": {"箱": max(1, int(box_ratio)), "件": 1}}, actor=actor,
    )
    cleaning_orchestrator.update_cleaning_operator(
        conn, op_id="cop_06_zero_fill", is_enabled=not is_discrete, actor=actor,
    )
    cleaning_orchestrator.update_cleaning_operator(
        conn, op_id="cop_08_return_redflush", is_enabled=True,
        params={"mode": "redflush_net" if (return_mode == "redflush_net" or is_ecom) else "flag_isolate", "redflush_lookback_weeks": 2},
        actor=actor,
    )
    cleaning_orchestrator.update_cleaning_operator(
        conn, op_id="cop_09_promo_outlier", is_enabled=True,
        params={"sigma_threshold": 4.5 if is_discrete else 3.0, "protect_promo_weeks": True}, actor=actor,
    )
    demand_orchestrator.update_demand_operator(conn, op_id="dop_stockout_uncensor", is_enabled=not is_discrete, actor=actor)
    demand_orchestrator.update_demand_operator(conn, op_id="dop_price_promo_elasticity", is_enabled=not is_discrete, actor=actor)
    aps_orchestrator.update_operator(
        conn, op_id="op_allergen_cip", is_enabled=cip_minutes > 0,
        params={"cip_duration_min": max(0, int(cip_minutes)), "push_to_end": cip_minutes > 0, "cip_on_allergen_switch": cip_minutes > 0},
        actor=actor,
    )
    aps_orchestrator.update_operator(
        conn, op_id="op_overtime_policy", is_enabled=daily_ot_cap_h > 0,
        params={"daily_ot_cap_h": max(0.0, float(daily_ot_cap_h))}, actor=actor,
    )
    aps_orchestrator.update_operator(conn, op_id="op_cpsat_solver", is_enabled=True, actor=actor)

    pol = autonomy_and_docs.update_autonomy_policy(conn, autonomy_mode=autonomy_mode, actor=actor)
    applied_items.append(f"分级自治已设为：{pol['mode_label']}")

    _save_progress(
        conn,
        {
            "current_step": max(1, min(6, int(current_step))),
            "completed_steps": list(range(1, max(1, min(6, int(current_step))) + 1)),
            "answers": {
                "enterprise_name": enterprise_name.strip(),
                "as_of_date": eff_date,
                "industry_pack_id": pack_id,
                "base_uom": base_uom.strip(),
                "box_ratio": box_ratio,
                "cip_minutes": cip_minutes,
                "daily_ot_cap_h": daily_ot_cap_h,
                "autonomy_mode": autonomy_mode,
            },
            "updated_at": now_iso(),
        },
    )

    initial_run = None
    if run_initial_plan:
        initial_run = autonomy_and_docs.run_full_chain_auto_plan(
            conn, factory="all", trigger_source="AI实施顾问冷启动", actor=actor
        )
        applied_items.append(f"已自动跑通首版全链路计划：{initial_run['run_id']}（{initial_run['status']}）")

    append_audit(
        conn, actor=actor, action_type="AI实施顾问一键初始化", target_obj=pack_id,
        before_val="", after_val="；".join(applied_items)[:240], approval_status="已生效",
        notes="WP-D4 6 步开账向导完成配置",
    )
    return {
        "status": "ready",
        "industry_pack_id": pack_id,
        "industry_tpl": pack_id,
        "applied_items": applied_items,
        "autonomy_policy": pol,
        "initial_run": initial_run,
        "health_check": get_onboarding_health_check(conn),
    }
