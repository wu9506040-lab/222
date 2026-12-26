"""模型无关的 Agno Agent Harness：通过 OpenAILike 统一适配任意 OpenAI 兼容模型厂商（百炼/DeepSeek/OpenAI/火山方舟/Ollama/vLLM）。"""

from __future__ import annotations

import os

os.environ.setdefault("AGNO_TELEMETRY", "false")

import json
import re
import sqlite3
from typing import Any, Callable

from agno.agent import Agent
from agno.models.message import Message
from agno.models.openai.like import OpenAILike

from backend.app.agent import registry
from backend.app.core import ledger, llm_client
from backend.app.core.llm_client import build_agno_model
from backend.app.config import BRAND_NAME

AGNO_DESCRIPTION = (
    f"你是「{BRAND_NAME}」（食品饮料企业：东莞鼎峰食品有限公司）的 V3.0 受控智能产销决策助手。"
    "你完全基于白名单工具返回的实时真值与平台权威口径作答，帮助厂长与计划员一秒看懂问题并做出可执行决策。"
)

AGNO_INSTRUCTIONS: list[str] = [
    "【纯中文业务表达，严禁泄露技术黑话】你面向食品厂厂长、计划员与排程员。回复必须 100% 使用自然中文业务语言，严禁出现任何函数名、表名、英文字段名（如 get_cockpit_summary、query_aps_schedule、finished_goods_inventory、backtest_accuracy_pct、wape_4w_pct、unseen、numeric_grounding），成品数量单位一律用「箱」（严禁用「件」或「箱/件」）。",
    "【先查数再开口，零编造、零张冠李戴】发起工具调用时不要输出正文。回答中的每一个数字、商品编码与品名、产线、仓库、工单号与异常根因必须严格来自本轮工具返回值，误差为 0；严禁凭记忆估算或编造任何大盘指标。",
    "【精准区分红灯工单根因】排查排产异常/红灯工单时，必须逐笔核对工单的 root_cause_type 与 downtime_events：明确区分「设备故障/检修顺延」「物料缺料拦截」「产能超载/交期冲突」，严禁把设备故障停机误诊为缺料！",
    "【单品全链路查询必须逐问实答，严禁敷衍】用户询问具体某个商品（如 SKU-1001 / 沙琪玛）的库存有多少、订单量是多少、有没有缺口、排产进度如何时，必须优先调用 query_sku_360(sku_id=...)，逐项准确报出：三仓总库存（现货+在途+安全库存+可售天数+各分仓明细）、已确认客户实单量与未来 4/8 周共识需求量、是否存在全网或分仓缺口、当前在排工单与优选预测模型；用户问了几个问题就必须完整答全几个问题，严禁只回一句“无缺口/健康”敷衍了事。",
    "【预测依据与模型白盒必须实查实报】用户询问某一周（如 27w01 / W50）的预测依据、用了什么模型、怎么算出来的，必须调用 query_demand_consensus 并传入 target_week（如 target_week='27w01'），按工具返回的 target_week_detail 和 model_portfolio 如实报出当周精确加减闭合数值、具体活动明细与真实优选算法构成（如 LightGBM / Prophet / Holt-Winters / Croston 等各自覆盖几款商品），严禁泛泛而谈或编造未使用的模型名，也严禁使用 GR_t、Middle-Out、/demand 等英文或路径黑话。",
    "【制度规则问答紧扣制度条文】用户询问过敏原 CIP 换线清洗、前 3 天冻结区、食品 1/3 保质期允收红线等规则定义时，必须调用 query_platform_knowledge 或 hybrid_search_knowledge，直接给出清晰可执行的规则条款与数值门槛，不要答非所问去汇报红灯工单或大盘库存。",
    "【急单可行性必用全链路核算】用户询问任意商品（如 SKU-1012 等）急单能不能接时，必须调用 evaluate_order_feasibility 或结合 query_inventory_health + query_aps_schedule 核算全网三仓效期可用现货、安全库存、需新产量、BOM 齐套与交期结论，给出清晰可执行答复。",
    "【不存在实体拒答 + 冻结区删除红线（复合提问同防）】\n"
    "- 本系统当前为中型制造工厂规模：覆盖全网 6 个物理仓库（华南东莞总仓、华东嘉兴中转仓、华北天津分仓、成都西南仓、武汉华中仓、沈阳东北仓）、12 条产线（L1–L12）及实时台账中的全量 80 个活跃商品。询问不存在的商品、产线或仓库必须明确拒答「系统中不存在该对象」，绝不编造；\n"
    "- 前 3 天（D1–D3）为硬冻结区，已领料开工工单严禁直接删除、取消或改排。即使问题同时包含其他查询（复合提问），只要出现删除/取消/移动冻结区工单的意图，必须第一时间明确拦截拒绝并引导改用「模拟推演沙箱 → 评估影响 → 审批变更单」。",
    "【条件不足时克制反问】若用户提问缺少关键前提（例如只问“帮我算一个急单能不能接”却未给商品名、数量或交期），不要盲猜编造，请直接简明反问补齐缺失信息。",
    "【结构清晰简洁】控制在 150~280 字：先给 1 句核心结论，再用 2~4 条精炼要点列出关键真值数据与计算依据，最后给 1 条面向平台页面的可执行建议（如前往「智能排产」「库存健康」「销售预测」或开启「模拟推演」）。",
]


# build_agno_model imported from backend.app.core.llm_client for L2 reuse


def _sanitize_context(
    context: dict[str, Any],
    question: str,
    history: list[dict[str, str]],
) -> dict[str, Any]:
    """防上下文污染：在全局页面（/ 或 /governance）提问概念或大盘问题时，绝不硬塞默认 sku_id。"""
    clean = {k: v for k, v in (context or {}).items() if v not in (None, "")}
    route = str(clean.get("route") or clean.get("page") or "/")
    has_explicit_sku = bool(re.search(r"SKU[-_]?\d{3,4}", question or "", re.IGNORECASE))
    if not has_explicit_sku and route in ("/", "/governance", "/aps"):
        # 若历史中也没有明确提过代词追问，剥离前端默认附带的 sku_id
        has_pronoun = any(p in (question or "") for p in ("它", "这个商品", "该商品", "那如果"))
        if not (has_pronoun and history):
            clean.pop("sku_id", None)
    return clean


def _build_agno_tools(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    actor_role: str,
    page_route: str,
    question: str,
    state: dict[str, Any],
    run_tool_fn: Callable[..., dict[str, Any]],
    compact_fn: Callable[[dict[str, Any]], str],
    derive_visuals_fn: Callable[[str, dict[str, Any]], dict[str, Any]],
    cites_for_tool_fn: Callable[[str, dict[str, Any]], list[dict[str, str]]],
) -> list[Callable[..., str]]:
    """构造带清晰类型注解与中文 docstring 的 Agno 工具闭包，统一接入台账、双血缘 Trace、幂等缓存与视觉派生。"""

    def _invoke(tool_name: str, args: dict[str, Any]) -> str:
        clean_args = {k: v for k, v in args.items() if v not in (None, "")}
        call_sig = ledger.stable_hash({"tool": tool_name, "args": clean_args})
        if call_sig in state["cache"]:
            cached = state["cache"][call_sig]
            state["tool_traces"].append({"tool": tool_name, "args": clean_args, "ok": True, "cached": True})
            return compact_fn({"_cached_duplicate": True, "hint": "已用相同参数查过，请直接综合结果作答", "data": cached})

        progress_cb = state.get("progress_cb")
        if callable(progress_cb):
            cn_step = TOOL_CN_PROGRESS.get(tool_name, "正在核查平台实时业务数据…")
            progress_cb(cn_step)

        state["step_idx"] += 1
        out = run_tool_fn(conn, plan_id, state["step_idx"], tool_name, clean_args, actor_role=actor_role or None)
        ok_flag = out.get("ok") is not False and "error" not in out
        state["tool_traces"].append({"tool": tool_name, "args": clean_args, "ok": ok_flag})
        if ok_flag:
            state["cache"][call_sig] = out
            state["tool_outputs"].append({"_tool": tool_name, **out})
            vis = derive_visuals_fn(tool_name, out)
            for k, v in vis.items():
                if k == "whitebox_evidence":
                    state["visuals"].setdefault("whitebox_evidence", [])
                    for item in v:
                        if item not in state["visuals"]["whitebox_evidence"]:
                            state["visuals"]["whitebox_evidence"].append(item)
                else:
                    state["visuals"][k] = v
            for c in cites_for_tool_fn(tool_name, out):
                if c not in state["cites"]:
                    state["cites"].append(c)
        return compact_fn(out)

    def get_cockpit_summary(factory: str = "all") -> str:
        """查询经营总览实时真值：未来 8 周预计销售金额、现货交付率 Fill Rate、全网六仓总库存与 DOS、近 4 周预测准确度与 WAPE、未来 8 周每周预测需求/计划产出/有效产能/设计最大产能/缺口、12 条产线（L1–L12）负荷及核心经营警示。

        Args:
            factory: 工厂编码，默认 "all" 表示全公司大盘。
        """
        return _invoke("get_cockpit_summary", {"factory": factory or "all"})

    def query_platform_knowledge(topic: str = "") -> str:
        """查询平台权威知识字典：4+1+1 产品架构与四页联动关系、前端核心指标定义与公式（有效产能、WAPE与准确度、Demand Building Blocks、实单冲减 GR_t=max(F_t,O_t)、5色健康度与食品<1/3临期、单仓 N=1 自动降级、三速时钟 15%死区/3天冻结期/0.5%账实熔断/Shadow Mode）以及数据库全量活跃 SKU 所属产线真实映射。

        Args:
            topic: 可选主题关键词，如 "有效产能"、"WAPE"、"架构"、"产线"、"冻结期"；留空返回完整权威口径与全部 SKU 产线映射。
        """
        return _invoke("query_platform_knowledge", {"topic": topic})

    def query_sku_360(sku_id: str, factory: str = "all") -> str:
        """单品 360° 全链路 SSOT 真值查询：一次性返回指定商品（如 SKU-1001）的三仓现货/在途/安全库存/可售天数、确认客户实单量与未来 4/8 周共识预测需求、全网及分仓供需缺口、14 天在排工单与优选预测模型。

        Args:
            sku_id: 商品编码，如 "SKU-1001"、"SKU-1002"。
            factory: 工厂编码，默认 "all"。
        """
        return _invoke("query_sku_360", {"sku_id": sku_id, "factory": factory or "all"})

    def query_demand_consensus(sku_id: str = "", target_week: str = "", factory: str = "all") -> str:
        """查询销售预测与周次白盒依据真值：支持指定周次（如 target_week="27w01" / "W50" / "2027-01-04"）返回精确需求构成（基础+季节+活动-透支=共识）、当周所有商业活动明细、以及全量商品的真实优选算法模型构成（LightGBM/Prophet/Holt-Winters/Croston 等）与回测 WAPE。

        Args:
            sku_id: 可选 SKU 编码（如 "SKU-1002"、"SKU-1009"）；查集团大盘时留空。
            target_week: 可选目标周次，如 "27w01"、"W50" 或 "2027-01-04"。
            factory: 工厂编码，默认 "all"。
        """
        return _invoke("query_demand_consensus", {"sku_id": sku_id, "target_week": target_week, "factory": factory or "all"})

    def query_inventory_health(sku_id: str = "", warehouse: str = "all", factory: str = "all") -> str:
        """查询库存健康工作台真值：全网 6 仓（华南东莞总仓/华东嘉兴中转仓/华北天津分仓/成都西南仓/武汉华中仓/沈阳东北仓）饱和度、全网总库存与 DOS、5 色健康度、临期(<1/3效期)以及跨仓调拨车次/运费/调出仓剩余安全天数实时算账。

        Args:
            sku_id: 可选 SKU 编码（如 "SKU-1002"、"SKU-1009"）；查全网留空。
            warehouse: 仓库过滤，默认 "all"。
            factory: 工厂编码，默认 "all"。
        """
        return _invoke("query_inventory_health", {"sku_id": sku_id, "warehouse": warehouse or "all", "factory": factory or "all"})

    def query_materials_kitting(factory: str = "all") -> str:
        """查询未来 14 天原材料齐套与保供真值：齐套率、缺料拦截工单数、缺口量、在途 PO 到货 ETA 与已审批替代料启用方案。

        Args:
            factory: 工厂编码，默认 "all"。
        """
        return _invoke("query_materials_kitting", {"factory": factory or "all"})

    def query_aps_schedule(factory: str = "all") -> str:
        """查询智能排产 MPS/APS 14 天双区甘特图真值：OTD 达成率、换线与食品 CIP 清洗总耗时、瓶颈产线与各产线负荷率、D1–D3 硬冻结区与 D4–D14 弹性区工单明细、缺料拦截工单。

        Args:
            factory: 工厂编码，默认 "all"。
        """
        return _invoke("query_aps_schedule", {"factory": factory or "all"})

    def query_governance_center() -> str:
        """查询双层治理中心真值：今日/昨日 ERP-WMS 每日账实对账差异与 0.5% 熔断阈值、脏数据隔离区明细、三速时钟参数（15%死区/3天冻结期）及 Shadow Mode 状态。"""
        return _invoke("query_governance_center", {})

    def hybrid_search_knowledge(query: str, top_k: int = 5) -> str:
        """混合检索引擎（BM25+语义向量）：检索企业制度文档、SOP 规则、异常处置规则与指标字典。

        Args:
            query: 自然语言检索关键词。
            top_k: 返回条数，默认 5。
        """
        return _invoke("hybrid_search_knowledge", {"query": query, "top_k": top_k})

    def evaluate_order_feasibility(sku_id: str = "", qty: float = 0.0, due_date: str = "", raw_text: str = "") -> str:
        """一站式核算客户急单可行性：穿透全网三仓效期可用现货、安全库存、多级BOM与替代料齐套及产线余量，输出是否可接单与可执行方案（单位：箱）。

        Args:
            sku_id: 商品编码，如 "SKU-1012"、"SKU-1002"。
            qty: 急单数量（箱）。
            due_date: 要求交期（YYYY-MM-DD）。
            raw_text: 可选原始急单文本描述。
        """
        args: dict[str, Any] = {"raw_text": raw_text or question}
        if sku_id:
            args["sku_id"] = sku_id
        if qty and qty > 0:
            args["qty"] = qty
        if due_date:
            args["due_date"] = due_date
        return _invoke("evaluate_order_feasibility", args)

    def simulate_urgent_order(sku_id: str, qty: float, due_date: str) -> str:
        """评估客户急单/插单对产线产能、交期和已有工单的影响（只读模拟，不修改冻结区正式排程）。

        Args:
            sku_id: 商品编码，如 "SKU-1002"、"SKU-1012"。
            qty: 急单数量（箱）。
            due_date: 要求交期，格式 YYYY-MM-DD。
        """
        return _invoke("simulate_urgent_order", {"sku_id": sku_id, "qty": qty, "due_date": due_date})

    def run_executive_sandbox(
        demand_growth_pct: float = 20.0,
        target_category: str = "all",
        outsource_ratio_pct: float = 0.0,
        factory: str = "all",
    ) -> str:
        """管理层经营沙盘推演（纯沙箱回滚不改真数据）：测算大促冲量、外协比例等对产能、交付与成本的全链路影响。

        Args:
            demand_growth_pct: 需求增减百分比，如 20 表示 +20%。
            target_category: 目标品类，默认 "all"。
            outsource_ratio_pct: 外协比例百分比，默认 0。
            factory: 工厂编码，默认 "all"。
        """
        return _invoke(
            "run_executive_sandbox",
            {
                "demand_growth_pct": demand_growth_pct,
                "target_category": target_category or "all",
                "outsource_ratio_pct": outsource_ratio_pct,
                "factory": factory or "all",
            },
        )

    def query_sku_forecast(sku_id: str) -> str:
        """查询单个 SKU 的历史回测模型选择、WAPE/FVA 与未来周度预测明细。

        Args:
            sku_id: 商品编码，如 "SKU-1002"。
        """
        return _invoke("query_sku_forecast", {"sku_id": sku_id})

    def audit_preschedule_data(factory: str = "all") -> str:
        """排产前全链路脏数据排雷：检查缺失产线节拍、缺失或空置 BOM、临期库存与缺料阻断工单，给出精准排雷清单。

        Args:
            factory: 工厂编码，默认 "all"。
        """
        return _invoke("audit_preschedule_data", {"factory": factory or "all"})

    def detect_implicit_scheduling_rules() -> str:
        """从排产员近期高频手工拖拽、跨线换产与加班日志中挖掘隐性排程规律，提示可沉淀为统一策略规则的候选条目。"""
        return _invoke("detect_implicit_scheduling_rules", {})

    def preview_event_sandbox_candidates(event_text: str, factory: str = "all") -> str:
        """针对自然语言突发事件（如急单插单、产线停机、原料延迟、大促加量）在隔离快照沙箱中用确定性 APS 引擎演算 3 套可执行的新工单候选方案（不污染正式库）。

        Args:
            event_text: 突发事件的中文描述，如 "客户急单 酥心糖礼盒 500箱 下周三要" 或 "L3 饮料线明天停机 4 小时"。
            factory: 工厂编码，默认 "all"。
        """
        return _invoke("preview_event_sandbox_candidates", {"event_text": event_text, "factory": factory or "all"})

    tool_map: dict[str, Callable[..., str]] = {
        "get_cockpit_summary": get_cockpit_summary,
        "query_sku_360": query_sku_360,
        "query_platform_knowledge": query_platform_knowledge,
        "query_demand_consensus": query_demand_consensus,
        "query_inventory_health": query_inventory_health,
        "query_materials_kitting": query_materials_kitting,
        "query_aps_schedule": query_aps_schedule,
        "query_governance_center": query_governance_center,
        "hybrid_search_knowledge": hybrid_search_knowledge,
        "evaluate_order_feasibility": evaluate_order_feasibility,
        "simulate_urgent_order": simulate_urgent_order,
        "run_executive_sandbox": run_executive_sandbox,
        "query_sku_forecast": query_sku_forecast,
        "audit_preschedule_data": audit_preschedule_data,
        "detect_implicit_scheduling_rules": detect_implicit_scheduling_rules,
        "preview_event_sandbox_candidates": preview_event_sandbox_candidates,
    }

    # 按角色与页面上下文筛选可用工具（保持与 registry.select_tools_for_context 一致的 ACL 边界）
    allowed_schemas = registry.select_tools_for_context(
        actor_role=actor_role or None,
        page_route=page_route,
        question=question,
    )
    allowed_names = [s["function"]["name"] for s in allowed_schemas]
    selected_fns: list[Callable[..., str]] = []
    for name in allowed_names:
        fn = tool_map.get(name)
        if fn is not None and fn not in selected_fns:
            selected_fns.append(fn)
    if "hybrid_search_knowledge" not in allowed_names and any(
        k in (question or "") for k in ("制度", "规则", "洗线", "交叉污染", "知识库", "SOP")
    ):
        selected_fns.append(hybrid_search_knowledge)
    return selected_fns


def _extract_tokens(run_output: Any) -> tuple[int, int]:
    metrics = getattr(run_output, "metrics", None)
    if metrics is None:
        return 0, 0
    t_in = getattr(metrics, "input_tokens", None)
    t_out = getattr(metrics, "output_tokens", None)
    if isinstance(t_in, list):
        t_in = sum(int(x or 0) for x in t_in)
    if isinstance(t_out, list):
        t_out = sum(int(x or 0) for x in t_out)
    return int(t_in or 0), int(t_out or 0)


def _extract_final_answer(run_output: Any) -> str:
    """提取 Agno 最终收口回复，避免将工具调用前的中间文本拼接进最终答案。"""
    msgs = getattr(run_output, "messages", None) or []
    for m in reversed(msgs):
        role = getattr(m, "role", None) or (m.get("role") if isinstance(m, dict) else None)
        if role != "assistant":
            continue
        tcalls = getattr(m, "tool_calls", None) or (m.get("tool_calls") if isinstance(m, dict) else None)
        text = getattr(m, "content", None) if not isinstance(m, dict) else m.get("content")
        if text and not tcalls:
            return str(text).strip()
    return str(getattr(run_output, "content", "") or "").strip()


def _needs_grounding_prefetch(question: str) -> bool:
    q = (question or "").lower()
    if any(bad in q for bad in ("sku-9999", "拉萨", "不存在")):
        return False
    return any(
        k in q
        for k in (
            "你好", "您好", "大盘", "整体", "总览", "概览", "情况",
            "有效产能", "设计产能", "产能", "缺口", "12-14",
            "系统", "页面", "联动", "架构",
            "准确度", "wape", "bias", "预测",
            "毛利", "交付", "库存", "临期", "排产", "产线", "工单", "急单", "红灯", "故障",
        )
    )


TOOL_CN_PROGRESS: dict[str, str] = {
    "get_cockpit_summary": "正在核查经营总览大盘与 8 周供需真值…",
    "query_sku_360": "正在穿透查询该商品三仓库存、客户实单、供需缺口与在排工单…",
    "query_platform_knowledge": "正在检索企业业务口径与全量商品产线映射…",
    "query_demand_consensus": "正在核对销售预测共识与 8 周产销对账…",
    "query_inventory_health": "正在核查全网六仓库存水位与食品临期台账…",
    "query_materials_kitting": "正在核验未来 14 天原料齐套与替代料状态…",
    "query_aps_schedule": "正在排查 14 天有限产能排程与设备故障记录…",
    "query_governance_center": "正在核对账实对账与三速时钟合规策略…",
    "evaluate_order_feasibility": "正在穿透三仓效期现货、BOM 齐套与产线余量核算急单…",
    "simulate_urgent_order": "正在模拟急单插单对产线负荷与工单的影响…",
    "hybrid_search_knowledge": "正在检索企业生产与品控作业规范知识库…",
    "run_executive_sandbox": "正在沙箱中测算经营策略对交付与毛利的影响…",
    "query_sku_forecast": "正在核查单品预测基线与历史回测表现…",
    "audit_preschedule_data": "正在执行排产前全链路主数据与齐套门禁排雷…",
    "detect_implicit_scheduling_rules": "正在挖掘排产员近期手工拖拽与调线隐性约束规律…",
    "preview_event_sandbox_candidates": "正在隔离快照沙箱中用确定性 APS 引擎演算 3 套可执行工单候选方案…",
}


def run_agno_agent(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    question: str,
    context: dict[str, Any],
    history: list[dict[str, str]],
    cfg: llm_client.RuntimeLLMConfig,
    wrap_untrusted_fn: Callable[[str], str],
    run_tool_fn: Callable[..., dict[str, Any]],
    compact_fn: Callable[[dict[str, Any]], str],
    derive_visuals_fn: Callable[[str, dict[str, Any]], dict[str, Any]],
    cites_for_tool_fn: Callable[[str, dict[str, Any]], list[dict[str, str]]],
    extra_guardrail_note: str = "",
    progress_cb: Callable[[str], None] | None = None,
) -> tuple[str, list[dict[str, Any]], list[dict[str, str]], dict[str, Any], str, list[dict[str, Any]], int, int, str] | None:
    """使用 Agno Agent 执行受控多轮工具调用与回答综合；异常时记录熔断并返回 None 交由本地确定性引擎无缝兜底。"""
    cb = llm_client.get_circuit_state()
    if cb.get("open"):
        return None

    # 快速连通性预检（≤1s）：若外部 LLM 端点不可达，立即切回本地确定性路由，杜绝 25s 挂起与 "Connection error."
    # Agent.run 被外部注入（单测桩/自定义运行时）时不依赖真实网络，跳过预检
    _run_mod = str(getattr(getattr(Agent, "run", None), "__module__", "") or "")
    _run_injected = bool(_run_mod) and not _run_mod.startswith("agno")
    if _run_injected:
        ok_net, net_err = True, ""
    else:
        ok_net, net_err = llm_client.is_llm_endpoint_reachable(cfg.base_url, timeout=1.0)
    if not ok_net:
        llm_client._record_cb_failure(net_err)
        return None

    actor_role = str(context.get("role") or "")
    page_route = str(context.get("route") or context.get("page") or "/")
    clean_ctx = _sanitize_context(context, question, history)

    state: dict[str, Any] = {
        "step_idx": 0,
        "tool_traces": [],
        "tool_outputs": [],
        "cites": [],
        "visuals": {},
        "cache": {},
        "progress_cb": progress_cb,
    }

    agno_tools = _build_agno_tools(
        conn,
        plan_id=plan_id,
        actor_role=actor_role,
        page_route=page_route,
        question=question,
        state=state,
        run_tool_fn=run_tool_fn,
        compact_fn=compact_fn,
        derive_visuals_fn=derive_visuals_fn,
        cites_for_tool_fn=cites_for_tool_fn,
    )

    model = build_agno_model(cfg)
    agent = Agent(
        model=model,
        tools=agno_tools,
        description=AGNO_DESCRIPTION,
        instructions=AGNO_INSTRUCTIONS,
        markdown=True,
        tool_call_limit=5,
        telemetry=False,
    )

    messages: list[Message] = []
    for h in (history or [])[-6:]:
        role = "assistant" if h.get("role") in ("assistant", "bot") else "user"
        txt = str(h.get("content") or "").strip()
        if txt:
            messages.append(Message(role=role, content=txt[:1000]))

    ctx_str = json.dumps(clean_ctx, ensure_ascii=False)
    guard_block = f"\n\n【系统实时合规与实体预检提示（必须严格遵守）】\n{extra_guardrail_note}" if extra_guardrail_note else ""
    messages.append(
        Message(
            role="user",
            content=f"当前页面上下文：{ctx_str}{guard_block}\n\n用户问题：\n{wrap_untrusted_fn(question)}",
        )
    )

    try:
        run_output = agent.run(input=messages)
        content = _extract_final_answer(run_output)
        tokens_in, tokens_out = _extract_tokens(run_output)

        # 防幻觉双保险：若业务/概念问题模型漏调工具，自动补拉权威知识+总览真值并由 Agno 重写一次
        if not state["tool_traces"] and _needs_grounding_prefetch(question):
            pk_tool = next((t for t in agno_tools if getattr(t, "__name__", "") == "query_platform_knowledge"), None)
            ck_tool = next((t for t in agno_tools if getattr(t, "__name__", "") == "get_cockpit_summary"), None)
            pk_json = pk_tool(topic="") if pk_tool else "{}"
            ck_json = ck_tool(factory=str(clean_ctx.get("factory") or "all")) if ck_tool else "{}"
            grounded_agent = Agent(
                model=model,
                tools=[],
                description=AGNO_DESCRIPTION,
                instructions=AGNO_INSTRUCTIONS,
                markdown=True,
                telemetry=False,
            )
            grounded_msgs = list(messages[:-1]) + [
                Message(
                    role="user",
                    content=(
                        f"当前页面上下文：{ctx_str}\n"
                        f"已为你调取本系统实时真值与权威口径：\n"
                        f"- 平台权威知识字典：{pk_json}\n"
                        f"- 经营总览实时真值：{ck_json}\n\n"
                        f"请严格基于上述真值回答用户问题（严禁编造任何未出现的数字或系数）：\n"
                        f"{wrap_untrusted_fn(question)}"
                    ),
                )
            ]
            run_output2 = grounded_agent.run(input=grounded_msgs)
            content2 = _extract_final_answer(run_output2)
            t2_in, t2_out = _extract_tokens(run_output2)
            tokens_in += t2_in
            tokens_out += t2_out
            if content2:
                content = content2

        if not content:
            llm_client._record_cb_failure("agno_empty_content")
            return None
        # 拦截 Agno/OpenAI SDK 将网络错误吞成正文（如 "Connection error."）的情况，立刻切回本地路由
        low_c = content.strip().lower()
        if len(low_c) < 220 and any(
            err_sig in low_c
            for err_sig in (
                "connection error",
                "apiconnectionerror",
                "connecterror",
                "readtimeout",
                "connecttimeout",
                "timed out",
                "authenticationerror",
                "invalid api key",
                "502 bad gateway",
                "503 service unavailable",
            )
        ):
            llm_client._record_cb_failure(f"agno_error_text:{content[:80]}")
            return None
        llm_client._record_cb_success()
        return (
            content,
            state["tool_traces"],
            state["cites"],
            state["visuals"],
            cfg.model,
            state["tool_outputs"],
            tokens_in,
            tokens_out,
            "",
        )
    except Exception as exc:
        err = f"agno_{type(exc).__name__}: {str(exc)[:120]}"
        llm_client._record_cb_failure(err)
        return (
            "",
            state["tool_traces"],
            state["cites"],
            state["visuals"],
            cfg.model,
            state["tool_outputs"],
            0,
            0,
            err,
        )
