"""主动式 AI 巡检决策方案包 + 全链路 FVA/KB 规则 ROI 复盘台 + 一句话全链路经验路由。"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from backend.app.core import llm_client
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import aps, aps_orchestrator, demand_orchestrator, execution, forecasting


def scan_proactive_decision_packs(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """事件驱动主动巡检：穿透库存/BOM/排产/MES/预测异常，提前算好待人工拍板的决策方案包。"""
    packs: list[dict[str, Any]] = []

    # 1. 缺料/瓶颈溢出排产建议
    aps_ov = aps.get_aps_overview(conn, factory=factory)
    active_plan = aps_ov["active_plan"]
    short_wos = [x for x in active_plan["items"] if x["status"] == "缺料待排"]
    ov_wos = [x for x in active_plan["items"] if x["status"] == "排不下"]
    if short_wos or ov_wos:
        sample_names = "、".join(dict.fromkeys(str(w["sku_name"]) for w in (ov_wos + short_wos)[:3]))
        total_cnt = len(short_wos) + len(ov_wos)
        packs.append(
            {
                "pack_id": "PACK-APS-BOTTLENECK",
                "domain": "生产排程",
                "severity": "高",
                "title": f"{total_cnt} 张工单待疏通（缺料 {len(short_wos)} 张 / 产能不足 {len(ov_wos)} 张）",
                "trigger_signal": f"涉及 {sample_names}；当前生效排程准时率 {active_plan['otd_pct']}%，换线耗时 {active_plan['setup_hours']}h。",
                "impact_chain": [
                    f"受影响工单 {total_cnt} 张",
                    f"当前准时率 {active_plan['otd_pct']}%",
                    "支持结合在途到料与跨线分流重排",
                ],
                "action_label": "启用跨线与到料重排",
                "method": "POST",
                "endpoint": "/aps/orchestration/run",
                "payload": {
                    "playbook_id": "PB-SPRINT",
                    "user_intent": "启用在途物料动态齐套时间窗、主备产线跨线自动分流与排程优化",
                    "factory": factory,
                },
                "target_route": "/aps",
            }
        )

    # 2. 车间实测节拍校准建议
    cals = execution.compute_mes_rate_calibrations(conn, factory=factory)
    drifted = [c for c in cals if c["needs_calibration"]]
    if drifted:
        worst = max(drifted, key=lambda x: abs(x["drift_pct"]))
        packs.append(
            {
                "pack_id": f"PACK-MES-CAL-{worst['line_code']}",
                "domain": "产线节拍",
                "severity": "高" if abs(worst["drift_pct"]) >= 12 else "中",
                "title": f"{worst['line_name']} 实测产能偏离设定值 {worst['drift_pct']:+.1f}%",
                "trigger_signal": f"近 {worst['report_count']} 单报工实测 {worst['actual_mes_rate']} 箱/小时（当前设定 {worst['configured_net_rate']} 箱/小时），建议校准以提升排程准度。",
                "impact_chain": [
                    f"实测节拍 {worst['actual_mes_rate']} 箱/h",
                    f"当前设定 {worst['configured_net_rate']} 箱/h",
                    f"建议调整至 {worst['suggested_net_rate']} 箱/h",
                ],
                "action_label": f"校准{worst['line_name']}节拍",
                "method": "POST",
                "endpoint": "/execution/calibrate-rate",
                "payload": {
                    "line_code": worst["line_code"],
                    "new_net_rate": worst["suggested_net_rate"],
                    "actor": "管理层校准",
                },
                "target_route": "/execution",
            }
        )

    # 3. 历史断货低估修正建议
    so_row = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM sales_history
        WHERE is_duplicate = '否' AND stockout_days >= 1 AND stockout_days < 7 AND actual_qty > 0
        """
    ).fetchone()
    so_cnt = int(so_row["cnt"] or 0) if so_row else 0
    dem_ov = forecasting.get_demand_overview(conn, factory=factory)
    if so_cnt > 0 or float(dem_ov["kpis"].get("baseline_wape") or 0) > 12.0:
        packs.append(
            {
                "pack_id": "PACK-DEMAND-PRECISION",
                "domain": "需求预测",
                "severity": "中",
                "title": f"发现 {so_cnt} 周历史断货少卖记录，建议还原真实需求",
                "trigger_signal": f"当前版本回测误差 {dem_ov['kpis']['baseline_wape']}%，历史缺货期数据可能压低畅销品未来备货预估。",
                "impact_chain": [
                    f"{so_cnt} 周断货记录待还原",
                    "自动重算未来 12 周预测与备货区间",
                ],
                "action_label": "还原断货并重算预测",
                "method": "POST",
                "endpoint": "/demand/orchestration/run",
                "payload": {
                    "playbook_id": "DPB-PEAK-PROMO",
                    "user_intent": "开启断货需求还原与备货风险区间重算",
                    "factory": factory,
                },
                "target_route": "/demand",
            }
        )

    # 4. 待确认异常提醒
    todo = conn.execute(
        "SELECT * FROM review_todos WHERE status = '待审核' ORDER BY submitted_at DESC, todo_id DESC LIMIT 1"
    ).fetchone()
    if todo:
        raw_adv = re.sub(r"^AI\s*建议[：:]\s*", "", str(todo["ai_advice"] or todo["title"]).strip())
        packs.append(
            {
                "pack_id": f"PACK-TODO-{todo['todo_id']}",
                "domain": "待确认事项",
                "severity": "中",
                "title": str(todo["title"]),
                "trigger_signal": raw_adv,
                "impact_chain": [
                    f"分类：{todo['todo_type']}",
                    "确认后自动生效并记住处理习惯",
                ],
                "action_label": "前往待办箱确认",
                "method": "POST",
                "endpoint": f"/ops/reviews/{todo['todo_id']}/act",
                "payload": {"action": "adopt", "write_kb_rule": True, "actor": "计划主管"},
                "target_route": "/ops",
            }
        )

    return {
        "scanned_at": now_iso(),
        "factory": factory,
        "pack_count": len(packs),
        "packs": packs,
    }


def get_ai_value_roi_dashboard(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """全链路 AI 价值与 KB 规则 ROI 复盘台：FVA 预测增值 + 编排草案采纳率 + KB 规则命中收益台账。"""
    aps_orchestrator.ensure_aps_orchestration_seeded(conn)
    demand_orchestrator.ensure_demand_orchestration_seeded(conn)

    fva = forecasting.compute_fva_attribution(conn, factory=factory)

    aps_drafts = [dict(r) for r in conn.execute("SELECT status, shadow_diff_json, created_kb_rule_id FROM aps_draft_runs").fetchall()]
    dem_drafts = [dict(r) for r in conn.execute("SELECT status, shadow_diff_json, created_kb_rule_id FROM demand_draft_runs").fetchall()]

    kb_rows = [dict(r) for r in conn.execute("SELECT * FROM knowledge_rules ORDER BY hit_count DESC, rule_id ASC").fetchall()]
    kb_ledger: list[dict[str, Any]] = []
    for r in kb_rows:
        hits = int(r["hit_count"] or 0)
        src = str(r["source"] or "系统内置")
        is_user = any(k in src for k in ("沉淀", "人工", "审核", "经验"))
        cat = str(r["category"])
        domain = (
            "有限排产"
            if cat in ("排产", "产能", "工艺", "合规")
            else "需求预测"
            if cat in ("模型", "需求事件", "预测")
            else "数据治理"
        )
        health = "高频高价值" if hits >= 3 else ("持续生效" if hits >= 1 else "零命中待复审")
        kb_ledger.append(
            {
                "rule_id": r["rule_id"],
                "category": cat,
                "domain": domain,
                "description": r["description"],
                "action": r["action"],
                "source": src,
                "status": r["status"],
                "hit_count": hits,
                "is_user_distilled": is_user,
                "health_status": health,
            }
        )

    return {
        "fva": fva,
        "orchestration_metrics": {
            "aps_drafts_total": len(aps_drafts),
            "aps_approved": sum(1 for d in aps_drafts if d["status"] == "已批准生效"),
            "aps_revised": sum(1 for d in aps_drafts if d["status"] == "已退回重排"),
            "demand_drafts_total": len(dem_drafts),
            "demand_approved": sum(1 for d in dem_drafts if d["status"] == "已批准发布"),
            "demand_revised": sum(1 for d in dem_drafts if d["status"] == "已退回重算"),
            "total_kb_rules": len(kb_ledger),
            "user_distilled_kb_rules": sum(1 for k in kb_ledger if k["is_user_distilled"]),
            "total_kb_hits": sum(k["hit_count"] for k in kb_ledger),
        },
        "kb_ledger": kb_ledger,
    }


def route_unified_experience(
    conn: sqlite3.Connection,
    *,
    experience_text: str,
    actor: str = "计划主管",
) -> dict[str, Any]:
    """一句话全链路经验路由沉淀：
    自动判定经验归属（有限排产 / 需求预测 / 数据治理），写入结构化 KB-* 规则并同步绑定更新对应编排层算子。
    """
    aps_orchestrator.ensure_aps_orchestration_seeded(conn)
    demand_orchestrator.ensure_demand_orchestration_seeded(conn)
    txt = experience_text.strip()
    if not txt:
        raise ValueError("请输入需要沉淀的业务经验描述")

    # 判定归属域（通用制造业核心词 + 动态扩展行业特征词，避免单一行业硬编码）
    aps_base_kw = (
        "产线", "加班", "清洗", "隔离", "换线", "换模", "换色", "缓冲", "保养",
        "跨线", "备线", "分流", "到料", "排产", "工单", "冻结", "班次", "模具", "工装",
    )
    ent_row = conn.execute("SELECT * FROM enterprise_config WHERE id = 1").fetchone()
    ent_dict = dict(ent_row) if ent_row else {}
    industry_txt = str(ent_dict.get("template_name") or ent_dict.get("industry_template") or ent_dict.get("enterprise_name") or "")
    industry_aps_extra = ("CIP", "cip", "过敏原", "杀菌", "清洁") if ("食品" in industry_txt or "快消" in industry_txt or "医药" in industry_txt) else ()
    aps_score = sum(1 for k in (aps_base_kw + industry_aps_extra) if k in txt)
    dem_score = sum(1 for k in ("预测", "断货", "还原", "误差", "因子", "分位数", "备货区间", "层级", "调和", "模型", "冷启动", "间歇", "集成", "安全库存") if k in txt)
    if aps_score >= dem_score and aps_score > 0:
        domain, category = "有限排产", "排产"
    elif dem_score > 0:
        domain, category = "需求预测", "模型"
    else:
        domain, category = "数据治理", "数据质量"

    rows = conn.execute("SELECT rule_id FROM knowledge_rules").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"KB-(\d+)", str(r["rule_id"])))]
    new_id = f"KB-{max(nums, default=14) + 1:03d}"

    desc = txt[:36] + ("…" if len(txt) > 36 else "")
    cond = f"{domain} AI 编排与执行流程自动触发"
    act = txt
    if llm_client.get_effective_llm_config(conn).configured:
        res, _ = llm_client.chat_json(
            conn,
            system_prompt="将企业计划员经验结构化为 JSON：{\"description\":\"20字内规则标题\",\"condition\":\"触发条件\",\"action\":\"可执行动作\"}。",
            user_prompt=txt,
            temperature=0.1,
        )
        if isinstance(res, dict) and res.get("description") and res.get("action"):
            desc = str(res["description"])[:40]
            cond = str(res.get("condition") or cond)[:120]
            act = str(res["action"])[:200]

    ts = now_iso()
    conn.execute(
        """
        INSERT INTO knowledge_rules
        (rule_id, category, description, condition, action, source, created_at, status, hit_count, notes)
        VALUES (?,?,?,?,?,'全链路经验路由沉淀',?,'生效',1,?)
        """,
        (new_id, category, desc, cond, act, ts[:10], f"由 {actor} 录入并自动路由至「{domain}」编排层"),
    )

    # 自动把结构化补丁绑定到对应编排层算子库
    applied_ops: list[str] = []
    if domain == "有限排产":
        cur_plan = {
            op["op_id"]: {"enabled": op["is_enabled"], "params": op["params"], "is_locked": op["is_locked"]}
            for op in aps_orchestrator._list_operators(conn)
        }
        patches, _notes = aps_orchestrator._extract_deterministic_patches(txt, cur_plan, source_label=new_id)
        for oid, patch in patches.items():
            if oid in cur_plan and not cur_plan[oid]["is_locked"]:
                aps_orchestrator.update_operator(
                    conn,
                    op_id=oid,
                    is_enabled=patch.get("enabled"),
                    params=patch.get("params"),
                    actor=f"{actor}({new_id})",
                )
                applied_ops.append(oid)
    elif domain == "需求预测":
        patches, _notes = demand_orchestrator._extract_demand_patches(txt, source_label=new_id)
        for oid, patch in patches.items():
            if oid != "dop_cleaning_guard":
                demand_orchestrator.update_demand_operator(
                    conn,
                    op_id=oid,
                    is_enabled=patch.get("enabled"),
                    params=patch.get("params"),
                    actor=f"{actor}({new_id})",
                )
                applied_ops.append(oid)

    append_audit(
        conn,
        actor=actor,
        action_type="全链路经验路由沉淀",
        target_obj=f"{new_id} → {domain}",
        before_val=txt[:100],
        after_val=f"已写入 {new_id}，自动绑定算子：{', '.join(applied_ops) if applied_ops else '规则检索生效'}",
        approval_status="已生效",
        notes=f"统一经验飞轮自动路由至 {domain}",
    )

    return {
        "created_rule": {
            "rule_id": new_id,
            "category": category,
            "description": desc,
            "condition": cond,
            "action": act,
        },
        "routed_domain": domain,
        "bound_operators": applied_ops,
        "summary": (
            f"已自动归类至「{domain}」并沉淀规则 {new_id}"
            + (f"，同步更新编排层算子 {', '.join(applied_ops)}" if applied_ops else "，后续 AI 编排将自动检索命中")
        ),
    }
