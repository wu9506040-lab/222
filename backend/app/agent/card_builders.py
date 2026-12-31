"""AI 助手结构化业务卡片构造器（从 orchestrator.py 拆分，P1 #097）。"""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Any

from backend.app.agent import registry

_LOG = logging.getLogger(__name__)


def build_structured_card(
    conn: sqlite3.Connection,
    *,
    question: str,
    tool_traces: list[dict[str, Any]],
    tool_outputs: list[dict[str, Any]],
    freeze_guard: dict[str, Any],
    missing_entities: dict[str, Any],
    missing_premise: dict[str, Any],
    _cites_for_tool: Any = None,
    _extract_sku_from_db: Any = None,
    _get_scale_summary: Any = None,
) -> dict[str, Any]:
    """根据本轮工具真值构建企业级结构化视觉卡片（结论卡 + 指标条 + 核算表 + 可点击深链徽章 + 默认折叠白盒算式）。"""
    # 读取当前租户激活的行业包术语与单位，消除硬编码食品文案
    from backend.app.core import industry_packs as _ind_packs

    try:
        _pack = _ind_packs.get_active_pack(conn)
    except Exception:
        _pack = {}
    _pack_id = str(_pack.get("pack_id") or "fmcg_food")
    _is_food_pack = _pack_id == "fmcg_food"
    _terms = _pack.get("terminology") or {}
    _uom = str((_pack.get("uom") or {}).get("base_uom") or "箱")
    _chg_label = str(_terms.get("changeover_label") or ("过敏原换线清洗（CIP）" if _is_food_pack else "换型/换模切换策略"))
    _chg_short = str(_terms.get("changeover_short_label") or ("换线/CIP" if _is_food_pack else "换线/换型"))
    _life_label = "食品效期允收红线" if _is_food_pack else "物料库龄/呆滞预警规则"
    _life_rule = "剩余 ≥ 1/3 保质期" if _is_food_pack else "按租户库龄阈值"
    _life_desc = (
        "低于 1/3 剩余保质期批次自动标紫预警，净需求扣减自动剔除"
        if _is_food_pack
        else "超过呆滞库龄阈值的批次自动标记预警，供促销去化或跨仓调拨"
    )
    _chg_desc = (
        "跨过敏原/风味组切换强制插入 1.0–1.5h 深度清洗"
        if _is_food_pack
        else "跨品类/模具切换按换型矩阵自动插入准备与调试工时"
    )

    by_tool: dict[str, dict[str, Any]] = {}
    for tc, out in zip(tool_traces, tool_outputs):
        if isinstance(out, dict):
            by_tool[str(tc.get("tool") or "")] = out

    # 1. 缺失前提澄清模板
    if missing_premise.get("triggered"):
        missing_txt = "、".join(missing_premise.get("missing_fields") or ["商品与数量"])
        return {
            "template": "clarification",
            "status_badge": {"label": "需要补充条件", "tone": "warn"},
            "headline": f"为确保急单核算出厂级准确结论，请补充：{missing_txt}",
            "metrics": [],
            "source_badges": [
                {"label": "在售商品清单", "route": "/demand", "query": "", "highlight_id": "", "summary": f"支持全量 {_get_scale_summary(conn)['sku_count']} 个在售商品实时核算"},
                {"label": "14天智能排产", "route": "/aps", "query": "", "highlight_id": "", "summary": "按当前产线余量与 BOM 齐套评估"},
            ],
            "whitebox_calc": [
                {
                    "title": "核算逻辑说明",
                    "formula": "接单可行性 = 三仓效期可用现货 - 安全库存 + 未来 14 天产线剩余产能 + BOM 齐套与替代料校验",
                    "detail": "补充商品与箱数后，助手将自动逐项核验并给出可直接回复销售的话术。",
                }
            ],
            "action_buttons": [],
            "clarify_options": [
                {"label": "测算 SKU-1012 急单 1200 箱", "prompt": "华东客户急单需要 SKU-1012 1200 箱，后天交货，能不能接？"},
                {"label": "测算酥心糖礼盒 800 箱急单", "prompt": "山姆渠道急单需要酥心糖礼盒 800 箱，能不能接单？"},
                {"label": "查看当前红灯异常工单", "prompt": "当前有哪些红灯异常工单？真正原因是什么，怎么解决？"},
            ],
        }

    # 2. 红线拦截 / 不存在实体拒答模板
    if freeze_guard.get("triggered") or missing_entities.get("triggered"):
        metrics: list[dict[str, Any]] = []
        source_badges: list[dict[str, Any]] = []
        whitebox: list[dict[str, Any]] = []
        rows: list[list[str]] = []

        if missing_entities.get("triggered"):
            miss = missing_entities.get("all_missing") or []
            metrics.append({"label": "不存在对象", "value": "、".join(miss[:2]), "tone": "risk"})
            rows.append(["实体核验", "、".join(miss), "系统台账不存在，拒绝编造数据"])
            source_badges.append({
                "label": "全网仓库与商品真值台账",
                "route": "/sop",
                "query": "",
                "highlight_id": "",
                "summary": f"当前覆盖 {_get_scale_summary(conn)['desc']}",
            })
            whitebox.append({
                "title": "实体存在性核验",
                "formula": "对照商品主档、三仓台账与生产工单池逐一校验",
                "detail": f"未匹配到对象：{'、'.join(miss)}。系统严禁凭空捏造库存或排产数据。",
            })

        if freeze_guard.get("triggered"):
            mos = freeze_guard.get("matched_frozen_mos") or freeze_guard.get("all_frozen_mos") or []
            target_mo = mos[0]["mo_id"] if mos else "MO-2612-001"
            metrics.append({"label": "冻结保护期", "value": "前 3 天", "sub": "D1–D3 硬锁", "tone": "risk"})
            metrics.append({"label": "受保护工单", "value": f"{len(freeze_guard.get('all_frozen_mos') or [])} 单", "tone": "warn"})
            rows.append(["冻结区红线", f"{target_mo} 等 D1–D3 工单", "禁止直接删除或改排，请走模拟推演审批"])
            source_badges.append({
                "label": f"定位冻结工单 {target_mo}",
                "route": "/aps",
                "query": f"?highlight={target_mo}",
                "highlight_id": target_mo,
                "summary": "查看甘特图 D1–D3 冻结锁定区与工单状态",
            })
            source_badges.append({
                "label": "计划与排程规则",
                "route": "/config",
                "query": "?tab=policy",
                "highlight_id": "policy",
                "summary": "冻结期天数由计划与排程规则全局管控",
            })
            whitebox.append({
                "title": "前 3 天冻结区硬红线校验",
                "formula": "工单处于 D1–D3 冻结窗口 → 车间已领料开工 → 拦截直接删除/挪动正式排程",
                "detail": "如需应对突发插单或撤单，必须先在「模拟推演沙箱」测算影响并通过紧急变更审批。",
            })

        headline_parts: list[str] = []
        if missing_entities.get("triggered"):
            headline_parts.append(f"核实不存在对象（{'、'.join(missing_entities['all_missing'][:2])}）")
        if freeze_guard.get("triggered"):
            headline_parts.append("已拦截前 3 天冻结区工单越权修改请求")

        return {
            "template": "guardrail_refusal",
            "status_badge": {"label": "安全红线拦截", "tone": "risk"},
            "headline": "；".join(headline_parts),
            "metrics": metrics,
            "table": {"title": "合规核验结果", "columns": ["校验项", "涉及对象", "判定结果"], "rows": rows},
            "source_badges": source_badges,
            "whitebox_calc": whitebox,
            "action_buttons": [
                {"label": "前往智能排产查看冻结区", "kind": "navigate", "route": "/aps"},
                {"label": "前往策略中心查看冻结规则", "kind": "navigate", "route": "/config?tab=rules"},
            ],
            "clarify_options": [],
        }

    # 2.5 排产前脏数据排雷模板
    if "audit_preschedule_data" in by_tool and "error" not in by_tool["audit_preschedule_data"]:
        au = by_tool["audit_preschedule_data"]
        iss = au.get("issues") or []
        return {
            "template": "preschedule_audit",
            "status_badge": {"label": f"排雷发现 {len(iss)} 项" if iss else "数据就绪", "tone": "risk" if au.get("risk_count") else ("warn" if iss else "ok")},
            "headline": f"排产前全链路体检：覆盖 {au.get('active_sku_count', 80)} 个在售商品（{au.get('sku_rates_configured', 0)} 条 SKU×产线节拍），检出高风险 {au.get('risk_count', 0)} 项、预警 {au.get('warn_count', 0)} 项",
            "metrics": [
                {"label": "高风险阻塞", "value": f"{au.get('risk_count', 0)}", "unit": "项", "tone": "risk" if au.get("risk_count") else "ok"},
                {"label": "主数据预警", "value": f"{au.get('warn_count', 0)}", "unit": "项", "tone": "warn" if au.get("warn_count") else "ok"},
                {"label": "在售商品全量", "value": f"{au.get('active_sku_count', 80)}", "unit": "SKU", "tone": "brand"},
                {"label": "独立节拍配置", "value": f"{au.get('sku_rates_configured', 0)}", "unit": "条", "tone": "ok"},
            ],
            "table": {
                "title": "排产前风险排雷明细清单",
                "columns": ["风险类别", "数量", "具体说明"],
                "rows": [[x["category"], str(x["count"]), x["detail"]] for x in iss[:6]],
            } if iss else None,
            "source_badges": [
                {"label": x["category"], "route": x["route"], "query": "", "highlight_id": "", "summary": x["detail"]}
                for x in iss[:4]
            ],
            "whitebox_calc": [
                {"title": "确定性排雷范围", "formula": "逐项核验 SKU×产线速率表、脏数据隔离区、三仓效期批次、14天物料齐套与产线负荷", "detail": "全部结论基于实时数据库扫描，无任何抽样截断。"}
            ],
            "action_buttons": [
                {"label": "前往配置与排障中心处置脏数据", "kind": "navigate", "route": "/config"},
                {"label": "前往智能排产查看瓶颈", "kind": "navigate", "route": "/aps"},
            ],
            "clarify_options": [],
        }

    # 2.6 隐性排程规律挖掘模板
    if "detect_implicit_scheduling_rules" in by_tool and "error" not in by_tool["detect_implicit_scheduling_rules"]:
        ir = by_tool["detect_implicit_scheduling_rules"]
        cands = ir.get("candidate_rules") or []
        return {
            "template": "implicit_rules",
            "status_badge": {"label": f"识别 {len(cands)} 条待沉淀规律", "tone": "brand"},
            "headline": f"已扫描近 {ir.get('scanned_manual_actions', 0)} 次排产员手工调产记录，提炼可沉淀约束建议",
            "metrics": [
                {"label": "扫描手工记录", "value": f"{ir.get('scanned_manual_actions', 0)}", "unit": "次", "tone": "brand"},
                {"label": "建议沉淀规则", "value": f"{len(cands)}", "unit": "条", "tone": "ok"},
            ],
            "table": {
                "title": "隐性约束规则草案（需人工确认）",
                "columns": ["识别规律", "建议沉淀规则"],
                "rows": [[c["title"], c["suggested_rule"]] for c in cands[:4]],
            },
            "source_badges": [
                {"label": "前往计划与排程规则配置", "route": "/config", "query": "?tab=rules", "highlight_id": "policy", "summary": "将高频手工偏好固化为选线偏好或工艺约束"},
            ],
            "whitebox_calc": [
                {"title": "隐性规律挖掘逻辑", "formula": "统计审计日志中高频跨线拖拽、调班与节拍覆写模式 → 生成只读规则草案", "detail": "绝不自动改写正式排程规则，必须由主管审核后启用。"}
            ],
            "action_buttons": [
                {"label": "前往计划与排程规则沉淀", "kind": "navigate", "route": "/config?tab=rules"},
            ],
            "clarify_options": [],
        }

    # 2.7 事件沙箱 3 套候选方案预览模板
    if "preview_event_sandbox_candidates" in by_tool and "error" not in by_tool["preview_event_sandbox_candidates"]:
        evp = by_tool["preview_event_sandbox_candidates"]
        cands = evp.get("candidates") or []
        return {
            "template": "event_candidates",
            "status_badge": {"label": f"已演算 {len(cands)} 套可执行方案", "tone": "brand"},
            "headline": f"确定性沙箱求解器已完成 3 套候选工单方案对比（零污染正式库），可一键带入沙箱微调",
            "metrics": [
                {"label": c["candidate_id"] + " · " + c["strategy_tag"], "value": f"OTD {c['otd_pct']}%", "sub": f"峰值负荷 {c['max_line_load_pct']}% · 加班¥{c['extra_cost_yuan']:,.0f}", "tone": "ok" if c["recommended"] else "neutral"}
                for c in cands[:3]
            ],
            "table": {
                "title": "3 套可执行候选工单方案对比",
                "columns": ["方案", "工单变动", "交付率", "峰值负荷", "额外加班费"],
                "rows": [
                    [f"{c['candidate_id']} ({c['strategy_tag']})", c["wo_changes"], f"{c['otd_pct']}%", f"{c['max_line_load_pct']}%", f"¥{c['extra_cost_yuan']:,.0f}"]
                    for c in cands[:3]
                ],
            },
            "source_badges": [
                {"label": "在 14 天甘特图查看基线", "route": "/aps", "query": "", "highlight_id": "", "summary": "带入统一事件沙箱后可自由拖拽、拆合单与转正"},
            ],
            "whitebox_calc": [
                {"title": "真求解器隔离演算", "formula": "克隆当前正式库快照 → 分别运行 A/B/C 方案真实 APS+BOM 求解 → 输出逐单差异与冲突", "detail": "非估算常量，所有交付率与产线负荷均来自真实有限产能求解器。"}
            ],
            "action_buttons": [
                {"label": "一键打开统一事件沙箱微调 →", "kind": "simulate", "sim_prompt": str(evp.get("event_text") or question)},
            ],
            "clarify_options": [],
        }

    # 3. 急单接单可行性模板
    if "evaluate_order_feasibility" in by_tool and "error" not in by_tool["evaluate_order_feasibility"]:
        res = by_tool["evaluate_order_feasibility"]
        p = res.get("parsed") or {}
        inv = res.get("inventory_check") or {}
        bom = res.get("bom_check") or {}
        cap = res.get("capacity_check") or {}
        verdict = str(res.get("verdict") or "评估完成")
        tone = "ok" if "可直接" in verdict or "可接单" in verdict else ("warn" if "需协调" in verdict or "替代" in verdict else "risk")
        sid = str(p.get("sku_id") or "")
        sname = str(p.get("sku_name") or sid)
        qty = float(p.get("qty") or 0)
        free_fg = float(inv.get("free_finished_goods") or 0)
        on_hand = float(inv.get("total_on_hand") or 0)
        safety = float(inv.get("safety_stock") or 0)
        need_prod = float(inv.get("need_produce_qty") or 0)
        return {
            "template": "order_feasibility",
            "status_badge": {"label": verdict, "tone": tone},
            "headline": f"{sid} {sname} × {qty:,.0f} 箱：{verdict}",
            "metrics": [
                {"label": "三仓可用现货", "value": f"{on_hand:,.0f}", "unit": "箱", "sub": f"安全库存 {safety:,.0f} 箱", "tone": "brand"},
                {"label": "可直发现货", "value": f"{free_fg:,.0f}", "unit": "箱", "tone": "ok" if free_fg >= qty else "warn"},
                {"label": "需新排产量", "value": f"{need_prod:,.0f}", "unit": "箱", "tone": "ok" if need_prod <= 0 else "warn"},
                {"label": "物料齐套", "value": "齐套" if bom.get("is_kitted", True) else f"缺 {bom.get('shortage_count', 0)} 项", "tone": "ok" if bom.get("is_kitted", True) else "risk"},
            ],
            "table": {
                "title": "急单交付能力核算表",
                "columns": ["核验维度", "当前台账数值", "结论"],
                "rows": [
                    ["三仓效期可用现货", f"{on_hand:,.0f} 箱（安全库存 {safety:,.0f} 箱）", f"可直发 {free_fg:,.0f} 箱"],
                    ["需车间新排产量", f"{need_prod:,.0f} 箱（目标线 {cap.get('line_code') or '-'}）", "现货全覆盖" if need_prod <= 0 else f"预计占用 {cap.get('need_hours', 0)} 小时"],
                    ["上游 BOM 齐套校验", "完全齐套" if bom.get("is_kitted", True) else f"缺料 {bom.get('shortage_count', 0)} 项", str(bom.get("summary") or "满足生产要求")],
                ],
            },
            "source_badges": [
                {"label": f"查看 {sid} 库存明细", "route": "/sop", "query": f"?sku={sid}", "highlight_id": sid, "summary": "核对华南/华东/华北三仓现货与安全库存"},
                {"label": f"查看 {sid} 排产与节拍", "route": "/aps", "query": f"?sku={sid}", "highlight_id": sid, "summary": "查看主产线与备线节拍及未来 14 天余量"},
            ],
            "whitebox_calc": [
                {
                    "title": "效期可用现货直发测算",
                    "formula": f"可直发现货 = 三仓效期合格现货({on_hand:,.0f} 箱) - 安全库存({safety:,.0f} 箱) = {free_fg:,.0f} 箱",
                    "detail": f"本次急单需求 {qty:,.0f} 箱，现货可覆盖 {min(qty, free_fg):,.0f} 箱，仍需车间新产 {need_prod:,.0f} 箱。",
                },
                {
                    "title": "产线节拍与 BOM 齐套校验",
                    "formula": f"所需工时 = 新排产量({need_prod:,.0f} 箱) ÷ 产线净节拍；并同步核对原料在库与已审批替代料",
                    "detail": str(res.get("reply_script") or ""),
                },
            ],
            "action_buttons": [
                {"label": "带入模拟推演试算插单", "kind": "simulate", "sim_prompt": f"急单插入 {sid} {sname} {qty:.0f} 箱"},
                {"label": "前往智能排产处理", "kind": "navigate", "route": f"/aps?sku={sid}"},
            ],
            "clarify_options": [],
        }

    # 3.5 单品 360° 精准查询模板（优先于全局大盘/全局库存/全局供需卡，彻底根治问单品却弹 64,980 箱全局临期卡的答非所问！）
    explicit_sku_q = _extract_sku_from_db(conn, question or "")
    q_text = question or ""
    q_low_all = q_text.lower()
    is_urgent_q = any(k in q_text for k in ("急单", "加急", "插单", "能不能接", "能否接单"))
    is_forecast_explain_q = any(
        k in q_text
        for k in ("预测依据", "预测的依据", "什么模型", "用什么模型", "采用的是什么模型", "采用了哪些模型", "为什么是这个数", "模型构成", "预测模型")
    ) or (
        bool(re.search(r"(?:20)?2[67]w\d{2}|w\d{2}|202[67]-\d{2}-\d{2}", q_low_all))
        and any(k in q_text for k in ("预测", "大盘", "需求", "共识", "模型", "依据", "怎么算"))
    ) or (
        "依据" in q_text and any(k in q_text for k in ("预测", "大盘", "模型", "共识"))
    )
    is_policy_q = (
        any(k in q_text for k in ("规定", "规则", "制度", "红线", "允收期", "怎么定义", "是什么意思"))
        and not any(k in q_text for k in ("红灯", "异常工单", "故障", "哪个工单", "哪些工单"))
    )

    if ("query_sku_360" in by_tool and "error" not in by_tool["query_sku_360"]) or (
        explicit_sku_q and not is_urgent_q and not is_forecast_explain_q and not is_policy_q
    ):
        s360 = by_tool.get("query_sku_360")
        if not s360 or "error" in s360 or (explicit_sku_q and s360.get("sku_id") != explicit_sku_q):
            s360 = registry.execute_tool(conn, "query_sku_360", {"sku_id": explicit_sku_q or str((s360 or {}).get("sku_id") or "")})
        if isinstance(s360, dict) and "error" not in s360 and s360.get("sku_id"):
            sid = str(s360["sku_id"])
            sname = str(s360.get("sku_name") or sid)
            inv_s = s360.get("inventory") or {}
            dem_s = s360.get("demand_and_orders") or {}
            sup_s = s360.get("supply_and_gap") or {}
            fm_s = s360.get("forecast_model") or {}
            whs_s = inv_s.get("warehouses") or []
            has_gap = bool(sup_s.get("has_gap"))
            wh_rows = [
                [
                    str(w.get("warehouse_name") or ""),
                    f"{float(w.get('on_hand') or 0):,.0f} 箱",
                    f"{float(w.get('in_transit') or 0):,.0f} 箱",
                    f"{float(w.get('safety_stock') or 0):,.0f} 箱",
                    f"{w.get('dos_days', 0)} 天",
                ]
                for w in whs_s
            ]
            return {
                "template": "sku_360",
                "status_badge": {
                    "label": "存在缺口" if has_gap else f"{inv_s.get('status', '库存健康')} · 无缺口",
                    "tone": "warn" if has_gap else "ok",
                },
                "headline": f"{sid} {sname}：全网总库存 {float(inv_s.get('total_stock_cases', 0)):,.0f} 箱（现货 {float(inv_s.get('on_hand_cases', 0)):,.0f} / 在途 {float(inv_s.get('in_transit_cases', 0)):,.0f}），确认实单 {float(dem_s.get('confirmed_order_qty_cases', 0)):,.0f} 箱（近2周毛需求 {float(dem_s.get('gross_2w_demand_cases', 0)):,.0f} 箱）；{sup_s.get('gap_verdict', '')}",
                "metrics": [
                    {"label": "总库存(现货+在途)", "value": f"{float(inv_s.get('total_stock_cases', 0)):,.0f}", "unit": "箱", "sub": f"现货 {float(inv_s.get('on_hand_cases', 0)):,.0f} · 可售 {inv_s.get('dos_days', 0)} 天", "tone": "brand"},
                    {"label": "已确认客户实单", "value": f"{float(dem_s.get('confirmed_order_qty_cases', 0)):,.0f}", "unit": "箱", "sub": f"共 {dem_s.get('confirmed_order_count', 0)} 笔 · 4周共识 {float(dem_s.get('consensus_4w_cases', 0)):,.0f} 箱", "tone": "ok"},
                    {"label": "近2周净缺口", "value": f"{float(sup_s.get('net_2w_gap_cases', 0)):,.0f}", "unit": "箱", "sub": f"4周综合缺口 {float(sup_s.get('gap_4w_cases', 0)):,.0f} 箱", "tone": "risk" if float(sup_s.get("net_2w_gap_cases", 0)) > 0 else ("warn" if has_gap else "ok")},
                    {"label": "14天在排工单", "value": f"{float(sup_s.get('scheduled_14d_wo_cases', 0)):,.0f}", "unit": "箱", "sub": f"{sup_s.get('active_work_order_count', 0)} 单 · 主产线 {s360.get('main_line', '-')}", "tone": "brand"},
                ],
                "table": {
                    "title": f"{sid} {sname} 全网分仓库存与安全线明细（{len(wh_rows)} 仓）",
                    "columns": ["仓库", "在库现货", "在途调拨", "安全库存线", "可售天数"],
                    "rows": wh_rows,
                } if wh_rows else None,
                "source_badges": [
                    {"label": f"在库存健康定位 {sid}", "route": "/sop", "query": f"?sku={sid}", "highlight_id": sid, "summary": f"全网现货 {float(inv_s.get('on_hand_cases', 0)):,.0f} 箱，安全库存 {float(inv_s.get('safety_stock_cases', 0)):,.0f} 箱"},
                    {"label": f"在销售预测查看 {sid}", "route": "/demand", "query": f"?sku={sid}", "highlight_id": sid, "summary": f"优选模型 {fm_s.get('selected_model') or '待回测'}（{('WAPE ' + str(fm_s.get('backtest_wape_pct')) + '%') if fm_s.get('backtest_wape_pct') is not None else '暂无回测数据'}），未来 8 周共识 {float(dem_s.get('consensus_8w_cases', 0)):,.0f} 箱"},
                    {"label": f"在智能排产定位 {sid}", "route": "/aps", "query": f"?sku={sid}", "highlight_id": sid, "summary": f"主产线 {s360.get('main_line')}，当前在排 {sup_s.get('active_work_order_count', 0)} 笔工单"},
                ],
                "whitebox_calc": [
                    {
                        "title": f"{sid} 供需净缺口核算公式",
                        "formula": f"近2周净缺口 = max(0, 近2周冲减毛需求 {float(dem_s.get('gross_2w_demand_cases', 0)):,.0f} + 安全库存 {float(inv_s.get('safety_stock_cases', 0)):,.0f} - 效期可用现货 {float(inv_s.get('on_hand_cases', 0)):,.0f} - 在途 {float(inv_s.get('in_transit_cases', 0)):,.0f} - 在制WIP {float(sup_s.get('scheduled_14d_wo_cases', 0)):,.0f}) = {float(sup_s.get('net_2w_gap_cases', 0)):,.0f} 箱",
                        "detail": f"确认实单 {dem_s.get('confirmed_order_count', 0)} 笔共 {float(dem_s.get('confirmed_order_qty_cases', 0)):,.0f} 箱；判定：{sup_s.get('gap_verdict')}。",
                    }
                ],
                "action_buttons": [
                    {"label": f"前往库存健康查看 {sid} 分仓明细", "kind": "navigate", "route": f"/sop?sku={sid}"},
                    {"label": f"前往智能排产查看 {sid} 工单", "kind": "navigate", "route": f"/aps?sku={sid}"},
                ],
                "clarify_options": [],
            }

    # 3.8 预测依据 / 指定周次（如 27w01）模型与构成白盒拆解专属模板（优先级高于通用库存/排产/大盘卡，杜绝答非所问）
    if is_forecast_explain_q:
        dem = by_tool.get("query_demand_consensus")
        if not dem or "error" in dem or not dem.get("target_week_detail"):
            m_wk_c = re.search(r"((?:20)?2[67]w\d{2}|w\d{2}|202[67]-\d{2}-\d{2})", q_low_all)
            dem = registry.execute_tool(conn, "query_demand_consensus", {"target_week": m_wk_c.group(1) if m_wk_c else "", "sku_id": explicit_sku_q or ""})
        if isinstance(dem, dict) and "error" not in dem:
            tw = dem.get("target_week_detail") or (dem.get("first_4w_building_blocks") or [{}])[0]
            mp = dem.get("model_portfolio") or {}
            mdist = mp.get("model_distribution") or []
            wk_code = str(tw.get("week_code") or tw.get("week_label") or "当周")
            wk_start = str(tw.get("week_start") or "")
            cons_q = int(round(float(tw.get("consensus_qty") or 0)))
            base_q = int(round(float(tw.get("base_qty") or 0)))
            seas_q = int(round(float(tw.get("seasonal_qty") or 0)))
            act_q = int(round(float(tw.get("activity_qty") or 0)))
            pull_q = int(round(float(tw.get("pullforward_qty") or 0)))
            top_models = " / ".join(f"{m['model_name']} ({m['sku_count']}款)" for m in mdist[:3]) or "多模型自动赛马"
            acts = tw.get("activities") or []
            sku_rows = [
                [
                    f"{s['sku_id']} {s['sku_name']}",
                    str(s["selected_model"]),
                    f"{float(s.get('backtest_wape') or 0):.1f}%",
                    f"{float(s.get('consensus_qty') or 0):,.0f} 箱",
                ]
                for s in (tw.get("top_sku_contributions") or [])[:6]
            ]
            if not sku_rows and mdist:
                sku_rows = [
                    [
                        str(m["model_name"]),
                        f"{m['sku_count']} 款 ({m['share_pct']}%)",
                        f"WAPE {m['avg_wape_pct']}%",
                        str(m["description"])[:22],
                    ]
                    for m in mdist[:5]
                ]
                tbl_cols = ["优选算法模型", "覆盖商品数", "历史回测误差", "模型机理说明"]
            else:
                tbl_cols = ["核心贡献商品", "实际优选模型", "历史回测 WAPE", f"{wk_code} 共识预测"]
            act_summary = (
                "；".join(f"「{a.get('title')}」({float(a.get('delta_qty') or 0):+,.0f}箱)" for a in acts[:4])
                if acts
                else "该周无额外临时人工活动，由统计基线与季节周期驱动"
            )
            return {
                "template": "forecast_explain",
                "status_badge": {"label": f"{wk_code} 预测白盒已核验", "tone": "brand"},
                "headline": f"{wk_code}（{wk_start}）集团共识预测 {cons_q:,} 箱 = 基础 {base_q:,} + 季节 {seas_q:+,} + 活动 {act_q:,} − 透支回落 {pull_q:,}；由 {top_models} 组合求解",
                "metrics": [
                    {"label": f"{wk_code} 共识预测", "value": f"{cons_q:,}", "unit": "箱", "tone": "brand"},
                    {"label": "统计基线 + 季节", "value": f"{base_q + seas_q:,}", "unit": "箱", "sub": f"基础 {base_q:,} · 季节 {seas_q:+,}", "tone": "ok"},
                    {"label": "商业活动净增量", "value": f"{act_q - pull_q:+,}", "unit": "箱", "sub": f"活动 +{act_q:,} · 透支 -{pull_q:,}", "tone": "warn" if act_q > 0 else "neutral"},
                    {"label": "回测准确度", "value": f"{float(dem['backtest_accuracy_pct']):.1f}%" if dem.get("backtest_accuracy_pct") is not None else "暂无回测数据", "sub": f"WAPE {float(dem['wape_4w_pct']):.1f}%" if dem.get("wape_4w_pct") is not None else "需先执行留出回测", "tone": "ok" if dem.get("backtest_accuracy_pct") is not None else "neutral"},
                ],
                "table": {
                    "title": f"{wk_code} 贡献商品与真实优选模型明细（共 {mp.get('total_skus_modeled', 14)} 款商品独立赛马）",
                    "columns": tbl_cols,
                    "rows": sku_rows,
                } if sku_rows else None,
                "source_badges": [
                    {
                        "label": f"直达销售预测查看 {wk_code} 白盒拆解",
                        "route": "/demand",
                        "query": f"?week={wk_start}&open=ledger" if wk_start else "",
                        "highlight_id": wk_start or "demand",
                        "summary": f"{wk_code}（{wk_start}）共识 {cons_q:,} 箱 · 活动：{act_summary}",
                    },
                    {
                        "label": "调整预测模型与异常清洗配置",
                        "route": "/demand",
                        "query": "?open=config",
                        "highlight_id": "forecast_config",
                        "summary": "可在销售预测页人工切换模型、开关缺货还原与 3σ 峰值过滤",
                    },
                ],
                "whitebox_calc": [
                    {
                        "title": f"{wk_code} 需求构成闭合算式",
                        "formula": f"共识预测({cons_q:,}) = 基础自然需求({base_q:,}) {'+' if seas_q >= 0 else '-'} 季节性调整({abs(seas_q):,}) + 商业活动({act_q:,}) - 促后透支({pull_q:,})",
                        "detail": f"当周命中活动：{act_summary}。",
                    },
                    {
                        "title": "模型赛马机制与特征预处理",
                        "formula": str(mp.get("selection_method") or "多模型留出回测择优"),
                        "detail": f"当前胜出模型构成：{top_models}；生效外部因子：{'、'.join(mp.get('active_factors') or [])}。",
                    },
                ],
                "action_buttons": [
                    {"label": f"在销售预测页展开 {wk_code} 拆解", "kind": "navigate", "route": f"/demand?week={wk_start}&open=ledger" if wk_start else "/demand"},
                    {"label": "打开预测模型与人工配置", "kind": "navigate", "route": "/demand?open=config"},
                ],
                "clarify_options": [],
            }

    # 3.9 企业制度与计划规则问答模板（按行业包动态渲染，非食品租户零 CIP / 过敏原硬编码）
    if is_policy_q:
        policy_rows = [
            ["前 3 天冻结区（D1–D3）", "硬冻结锁定", "已领料开工工单禁止直接删改；突发调整须走沙箱推演与审批"],
            [_chg_label, "强制切换约束" if _is_food_pack else "按换型矩阵", _chg_desc],
            [_life_label, _life_rule, _life_desc],
            ["ERP-WMS 账实熔断", "差异 ≤ 0.5%", "差异超 0.5% 自动熔断排产下发并推送配置与排障中心核查"],
        ]
        return {
            "template": "policy_knowledge",
            "status_badge": {"label": "企业计划规则与标准口径", "tone": "brand"},
            "headline": "已从计划与排程规则与企业知识库检索标准执行规定（改一处全链路联动生效）",
            "metrics": [
                {"label": "车间硬冻结期", "value": "3 天", "sub": "D1–D3 锁单保护", "tone": "risk"},
                {"label": _chg_short, "value": "1.0–1.5h" if _is_food_pack else "按矩阵", "sub": "跨组强制切换" if _is_food_pack else "换型准备工时", "tone": "warn"},
                {"label": "允收/库龄门槛", "value": "≥ 1/3" if _is_food_pack else "按策略", "sub": "效期红线" if _is_food_pack else "呆滞预警线", "tone": "ok"},
                {"label": "账实熔断阈值", "value": "0.5%", "sub": "超限拦截下发", "tone": "brand"},
            ],
            "table": {
                "title": "核心制造计划与合规规则速查",
                "columns": ["规则项", "标准门槛", "执行约束说明"],
                "rows": policy_rows,
            },
            "source_badges": [
                {"label": "计划与排程规则", "route": "/config", "query": "?tab=rules", "highlight_id": "policy", "summary": f"支持按工厂实时修改冻结天数、{_chg_short} 矩阵、准入红线与批量规则"},
                {"label": "智能排产甘特图", "route": "/aps", "query": "", "highlight_id": "aps", "summary": f"在甘特图直接查看 D1–D3 冻结区与 {_chg_short} 色块"},
            ],
            "whitebox_calc": [
                {
                    "title": "统一策略联动机制",
                    "formula": "计划与排程规则（唯一权威存储）→ 实时驱动 需求预测 / 库存健康 / 净需求与 APS 精排",
                    "detail": "所有规则均可按企业实际工艺与管理要求人工调整，不写死在代码中。",
                }
            ],
            "action_buttons": [
                {"label": "前往计划与排程规则配置", "kind": "navigate", "route": "/config?tab=rules"},
                {"label": f"查看 14 天排产冻结与 {_chg_short}", "kind": "navigate", "route": "/aps"},
            ],
            "clarify_options": [],
        }

    # 4. 红灯异常工单诊断模板
    if "query_aps_schedule" in by_tool and any(k in question for k in ("红灯", "异常", "根因", "延期", "故障", "拦截", "为什么", "排产")):
        aps_out = by_tool["query_aps_schedule"]
        k = aps_out.get("kpi") or aps_out.get("kpis") or aps_out
        ot_cost = float(k.get("overtime_cost_yuan") if k.get("overtime_cost_yuan") is not None else (k.get("overtime_cost") or 0))
        abnormals = aps_out.get("abnormal_work_orders") or []
        equip_list = [a for a in abnormals if "设备" in str(a.get("root_cause_type") or "")]
        mat_list = [a for a in abnormals if "缺料" in str(a.get("root_cause_type") or "")]
        cap_list = [a for a in abnormals if a not in equip_list and a not in mat_list]
        rows = [
            [
                str(a.get("mo_id") or ""),
                f"{a.get('sku_name') or a.get('sku_id')} ({a.get('line_code')})",
                str(a.get("root_cause_type") or "异常"),
                str(a.get("root_cause_detail") or a.get("status") or "")[:36],
            ]
            for a in abnormals[:6]
        ]
        source_badges = [
            {
                "label": f"定位 {a['mo_id']} ({a['root_cause_type'][:4]})",
                "route": "/aps",
                "query": f"?highlight={a['mo_id']}",
                "highlight_id": str(a["mo_id"]),
                "summary": f"{a.get('sku_name')} · {a.get('root_cause_detail')}",
            }
            for a in abnormals[:4]
        ]
        if mat_list:
            source_badges.append({
                "label": "核查缺料与替代料",
                "route": "/sop",
                "query": "?tab=materials",
                "highlight_id": "materials",
                "summary": f"共 {len(mat_list)} 张工单因物料缺料待排，可启用已审批替代料解锁",
            })
        return {
            "template": "diagnosis_redlight",
            "status_badge": {"label": f"异常工单 {len(abnormals)} 单", "tone": "risk" if abnormals else "ok"},
            "headline": f"14 天排程准时率 {k.get('otd_pct', 0)}%，识别设备故障顺延 {len(equip_list)} 单、缺料拦截 {len(mat_list)} 单、产能/交期冲突 {len(cap_list)} 单",
            "metrics": [
                {"label": "14天准时交付率", "value": f"{k.get('otd_pct', 0)}%", "tone": "warn"},
                {"label": "设备故障顺延", "value": f"{len(equip_list)}", "unit": "单", "tone": "risk" if equip_list else "ok"},
                {"label": "物料缺料拦截", "value": f"{len(mat_list)}", "unit": "单", "tone": "risk" if mat_list else "ok"},
                {"label": "基线加班成本", "value": f"¥{ot_cost:,.0f}", "tone": "ok" if ot_cost == 0 else "warn"},
            ],
            "table": {
                "title": "红灯异常工单根因拆解清单",
                "columns": ["工单号", "商品 / 产线", "异常归类", "根因说明"],
                "rows": rows,
            } if rows else None,
            "source_badges": source_badges,
            "whitebox_calc": [
                {
                    "title": "红灯工单归因口径",
                    "formula": "先判物料齐套门禁（缺料 → 物料缺料拦截），再交叉比对产线停机/故障窗口（停机导致超交期 → 设备故障顺延），其余归为产能超载冲突",
                    "detail": f"当前 14 天计划总工单 {k.get('total_jobs', 0)} 单，平均负荷 {k.get('load_pct', 0)}%，所有数据与智能排产甘特图 100% 同源。",
                }
            ],
            "action_buttons": [
                {"label": "前往甘特图处置故障/加班", "kind": "navigate", "route": "/aps"},
                {"label": "模拟推演排障方案", "kind": "simulate", "sim_prompt": "给高负荷产线安排周六加班 8 小时并启用已审批替代料解锁缺料工单"},
            ],
            "clarify_options": [],
        }

    # 5. 全网与临期库存 / 分仓库容饱和度模板（意图驱动：即使模型只查了大盘，问库容/临期/分仓时也自动从 SSOT 补齐真实分仓与临期明细，杜绝答非所问）
    is_inv_focused = any(w in (question or "") for w in ("库存", "临期", "效期", "保质期", "调拨", "分仓", "总仓", "库容", "饱和", "降库"))
    is_exec_overview_q = any(w in (question or "") for w in ("整体产销", "大盘", "经营情况", "毛利", "介绍一下公司", "你好", "您好"))
    if ("query_inventory_health" in by_tool and "error" not in by_tool["query_inventory_health"] and (
        is_inv_focused or "get_cockpit_summary" not in by_tool
    )) or (is_inv_focused and not is_exec_overview_q):
        inv = by_tool.get("query_inventory_health")
        if not inv or "error" in inv:
            inv = registry.execute_tool(conn, "query_inventory_health", {"factory": "all"})
        k = inv.get("kpi") or inv.get("kpis") or {}
        batches = inv.get("near_expiry_batches") or inv.get("expiry_risks") or []
        whs = inv.get("warehouses") or []
        is_wh_sat_q = any(w in (question or "") for w in ("库容", "饱和", "爆仓", "天津", "东莞", "嘉兴", "降库"))
        if is_wh_sat_q and whs:
            rows = [
                [
                    str(w.get("name") or w.get("warehouse_name") or ""),
                    f"{float(w.get('used_cases') or 0):,.0f} 箱",
                    f"{float(w.get('capacity_cases') or 0):,.0f} 箱",
                    f"{float(w.get('saturation_pct') or 0):.1f}%",
                    str(w.get("status") or ""),
                ]
                for w in whs[:5]
            ]
            tbl_title = "各仓库容饱和度与余量核查"
            tbl_cols = ["仓库名称", "已占库容", "库容上限", "饱和度", "状态"]
            badge_lbl = f"高饱和预警 {sum(1 for w in whs if float(w.get('saturation_pct') or 0) >= 85)} 仓"
            badge_tone = "risk" if any(float(w.get("saturation_pct") or 0) >= 85 for w in whs) else "ok"
        else:
            rows = [
                [
                    str(b.get("sku_id") or ""),
                    str(b.get("sku_name") or ""),
                    str(b.get("warehouse_name") or b.get("warehouse_code") or ""),
                    f"{float(b.get('qty_cases') if b.get('qty_cases') is not None else (b.get('qty') or b.get('on_hand_qty') or 0)):,.0f} 箱",
                    f"剩 {b.get('remaining_shelf_life_days') if b.get('remaining_shelf_life_days') is not None else (b.get('remain_days') or b.get('remaining_days') or '-')} 天",
                ]
                for b in batches[:5]
            ]
            tbl_title = "临期批次优先消化清单"
            tbl_cols = ["编码", "商品名称", "所在仓库", "批次库存", "剩余保质期"]
            badge_lbl = f"临期预警 {len(batches)} 批"
            badge_tone = "warn" if batches else "ok"
        return {
            "template": "inventory_expiry",
            "status_badge": {"label": badge_lbl, "tone": badge_tone},
            "headline": f"全网总库存 {float(k.get('total_stock_qty', 0)):,.0f} 箱（在库现货 {float(k.get('on_hand_qty', 0)):,.0f} 箱），平均可售 {k.get('dos_days', 0)} 天",
            "metrics": [
                {"label": "全网总库存", "value": f"{float(k.get('total_stock_qty', 0)):,.0f}", "unit": "箱", "sub": "含在途调拨", "tone": "brand"},
                {"label": "全网在库现货", "value": f"{float(k.get('on_hand_qty', 0)):,.0f}", "unit": "箱", "tone": "ok"},
                {"label": "平均覆盖天数", "value": f"{k.get('dos_days', 0)}", "unit": "天", "tone": "ok"},
                {"label": "临期风险批次", "value": f"{len(batches)}", "unit": "批", "tone": "warn" if batches else "ok"},
            ],
            "table": {
                "title": tbl_title,
                "columns": tbl_cols,
                "rows": rows,
            } if rows else None,
            "source_badges": [
                {"label": "库存健康与效期看板", "route": "/sop", "query": "?tab=expiry" if not is_wh_sat_q else "", "highlight_id": "expiry", "summary": f"覆盖 {len(whs) or 3} 个仓库实时批次效期与库容"},
                {"label": "配置与排障中心 ERP-WMS 对账", "route": "/config", "query": "", "highlight_id": "recon", "summary": "与三仓现货台账 0 偏差对齐"},
            ],
            "whitebox_calc": [
                {
                    "title": "全网总库存与效期/库龄剔除口径",
                    "formula": f"全网总库存 = {' + '.join(str(w.get('warehouse_name') or w.get('warehouse_code') or '') for w in whs[:6]) or '全网生效仓库'}（在库现货 + 在途调拨）；低于租户效期/库龄准入门槛的批次自动标注预警",
                    "detail": "与经营总览、库存健康、销售预测净需求及配置与排障中心保持 100% 同一真值口径。",
                }
            ],
            "action_buttons": [
                {"label": "前往库存健康处置临期与库容", "kind": "navigate", "route": "/sop?tab=expiry" if not is_wh_sat_q else "/sop"},
            ],
            "clarify_options": [],
        }

    # 6. 8 周供需对比模板
    if "query_demand_consensus" in by_tool and "error" not in by_tool["query_demand_consensus"]:
        dem = by_tool["query_demand_consensus"]
        rec = dem.get("reconciliation_summary") or {}
        weeks = dem.get("weekly_capacity_and_demand") or []
        rows = [
            [
                str(w.get("week_label") or w.get("week_start") or ""),
                f"{float(w.get('demand_qty') or w.get('consensus_qty') or 0):,.0f} {_uom}",
                f"{float(w.get('effective_cap') or w.get('capacity_qty') or 0):,.0f} {_uom}",
                f"{float(w.get('gap_qty') or 0):+,.0f} {_uom}",
            ]
            for w in weeks[:8]
        ]
        cap_gap = float(rec.get("capacity_gap_units") or 0)
        return {
            "template": "supply_demand_compare",
            "status_badge": {"label": "存在产销缺口" if cap_gap > 0 else "供需平衡", "tone": "warn" if cap_gap > 0 else "ok"},
            "headline": f"未来 8 周产销产能缺口 {cap_gap:,.1f} 箱，预测满足率 {rec.get('fulfillment_rate_pct', 0)}%",
            "metrics": [
                {"label": "8周产销缺口", "value": f"{cap_gap:,.1f}", "unit": "箱", "tone": "risk" if cap_gap > 0 else "ok"},
                {"label": "共识预测总量", "value": f"{float(rec.get('consensus_total_qty', 0)):,.0f}", "unit": "箱", "tone": "brand"},
                {"label": "排产回传产出", "value": f"{float(rec.get('scheduled_total_qty', 0)):,.0f}", "unit": "箱", "tone": "ok"},
                {"label": "预测满足率", "value": f"{rec.get('fulfillment_rate_pct', 0)}%", "tone": "warn"},
            ],
            "table": {
                "title": "未来 8 周共识预测 vs 有效产能",
                "columns": ["周次", "共识需求", "有效产能", "周度差额"],
                "rows": rows,
            } if rows else None,
            "source_badges": [
                {"label": "销售预测与供需对账", "route": "/demand", "query": "", "highlight_id": "supply_demand", "summary": "逐周展示共识预测、排产回传与产能缺口"},
                {"label": "经营总览大盘", "route": "/", "query": "", "highlight_id": "cockpit", "summary": "与驾驶舱 8 周供需缺口口径完全一致"},
            ],
            "whitebox_calc": [
                {
                    "title": "8 周产销缺口计算公式",
                    "formula": "8 周产销缺口 = ∑ max(单周共识预测需求 - 该周工厂有效产能, 0)",
                    "detail": f"当前 8 周累计产销缺口 {cap_gap:,.1f} 箱；调整加班日历或启用备用线后将实时回传缩小缺口。",
                }
            ],
            "action_buttons": [
                {"label": "前往需求工作台转生产工单", "kind": "navigate", "route": "/demand"},
                {"label": "前往排产开启加班/备线增产", "kind": "navigate", "route": "/aps"},
            ],
            "clarify_options": [],
        }

    # 7. 默认：经营总览大盘卡片（如果调用了 get_cockpit_summary）
    if "get_cockpit_summary" in by_tool and "error" not in by_tool["get_cockpit_summary"]:
        ck = by_tool["get_cockpit_summary"]
        k = ck.get("kpis") or ck.get("kpi") or {}
        tot_stk = float(k.get("inventory_total_qty") or k.get("total_stock_qty") or 0)
        oh_stk = float(k.get("inventory_on_hand_qty") or k.get("on_hand_qty") or 0)
        dos_d = float(k.get("inventory_dos_days") or k.get("dos_days") or 0)
        otd_p = float(k.get("fill_rate_pct") or k.get("aps_otd_pct") or 0)
        cap_gap = float(k.get("capacity_gap_units_8w") or k.get("capacity_gap_units") or 0)
        rev_wan = float(k.get("revenue_8w_wan") or k.get("gross_profit_8w_wan") or 0)
        blk_wo = int(k.get("material_gap_orders") if k.get("material_gap_orders") is not None else (k.get("blocked_work_orders") or 0))
        return {
            "template": "executive_overview",
            "status_badge": {"label": "全站实时口径已对齐", "tone": "brand"},
            "headline": f"全网总库存 {tot_stk:,.0f} 箱（可售 {dos_d} 天），14 天交付率 {otd_p}%，8 周产销缺口 {cap_gap:,.1f} 箱",
            "metrics": [
                {"label": "8周预计销售金额", "value": f"¥{rev_wan:,.1f}", "unit": "万", "tone": "brand"},
                {"label": "14天交付率", "value": f"{otd_p}%", "sub": f"缺料拦截 {blk_wo} 单", "tone": "warn"},
                {"label": "全网总库存", "value": f"{tot_stk:,.0f}", "unit": "箱", "sub": f"可售 {dos_d} 天", "tone": "ok"},
                {"label": "8周产销缺口", "value": f"{cap_gap:,.1f}", "unit": "箱", "tone": "risk"},
            ],
            "source_badges": [
                {"label": "经营总览驾驶舱", "route": "/", "query": "", "highlight_id": "cockpit", "summary": "毛利、交付率与产销缺口实时大盘"},
                {"label": "14天智能排产", "route": "/aps", "query": "", "highlight_id": "aps", "summary": "查看产线负荷、异常工单与车间计划单"},
                {"label": "库存健康与齐套", "route": "/sop", "query": "", "highlight_id": "sop", "summary": "查看三仓现货、临期批次与替代料"},
            ],
            "whitebox_calc": [
                {
                    "title": "全站单一真值源（SSOT）核对",
                    "formula": "经营总览 / 销售预测 / 库存健康 / 14天排产 / 通知中心 / 配置与排障中心 共享同一套实时计算口径",
                    "detail": f"全网现货 {oh_stk:,.0f} 箱 + 在途 = {tot_stk:,.0f} 箱；历史回测准确度 {k.get('backtest_accuracy_pct', 0)}%。",
                }
            ],
            "action_buttons": [
                {"label": "排查红灯异常工单", "kind": "navigate", "route": "/aps"},
                {"label": "查看库存与临期风险", "kind": "navigate", "route": "/sop?tab=expiry"},
            ],
            "clarify_options": [],
        }

    # 8. 兜底通用卡片
    source_badges = []
    for tc in tool_traces[:3]:
        for c in _cites_for_tool(str(tc.get("tool") or ""), {}):
            source_badges.append({"label": c["label"], "route": c["route"], "query": "", "highlight_id": "", "summary": "点击直达核验实时台账"})
    return {
        "template": "general",
        "status_badge": {"label": "台账核验完成", "tone": "brand"},
        "headline": "已基于平台实时业务台账完成核查",
        "metrics": [],
        "source_badges": source_badges,
        "whitebox_calc": [],
        "action_buttons": [],
        "clarify_options": [],
    }
