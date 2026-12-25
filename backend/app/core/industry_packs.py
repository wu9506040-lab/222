"""v12.6 三层可插拔架构注册中心：通用内核能力开关 + 计量单位/币种 + 行业配置包（Industry Pack）。

设计原则：
1. 通用计划内核只依赖抽象能力开关（cap_*）与 UOM/术语词典，绝不写死任何具体行业词、具体厂仓或物料 ID。
2. 切换行业包时，自动联动更新：能力开关默认值、计量单位/币种、前端术语词典、情报雷达订阅词、AI 快捷引导语。
3. 任意单项能力开关或计量单位均可按企业个性化覆盖，持久化于 system_kv 并记录审计日志。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from backend.app.db.connection import append_audit, now_iso

CAPABILITY_CATALOG: list[dict[str, str]] = [
    {
        "key": "cap_transit_drp",
        "name": "DRP 真实在途与收货闭环",
        "domain": "库存与网络",
        "description": "调拨下发先扣调出仓现货并进入调入仓在途（带运输天数与 ETA），确认收货后才转可用现货。",
    },
    {
        "key": "cap_lot_lifecycle",
        "name": "批次生命周期与渠道准入",
        "domain": "库存与网络",
        "description": "按生产/入库批次管理剩余寿命（FEFO）及客户/渠道差异化准入门槛。",
    },
    {
        "key": "cap_release_gate",
        "name": "完工放行门禁（Release Gate）",
        "domain": "质量与交付",
        "description": "完工入库后自动叠加放行等待时长（质检/老化/批签发/固化），未放行批次不计入可发 ATP。",
    },
    {
        "key": "cap_soft_peg",
        "name": "接单临时预占防超卖（Soft-Peg）",
        "domain": "接单与承诺",
        "description": "销售评估接单可行性后可一键创建限时预占，实时扣减可用现货，防止多笔急单并发超卖。",
    },
    {
        "key": "cap_execution_loop",
        "name": "执行闭环与偏差归因记分卡",
        "domain": "排产与执行",
        "description": "在 APS 内嵌 MES 节拍自动校准与滚动重排入口，并在经营总览输出跨部门偏差归因记分卡。",
    },
    {
        "key": "cap_secondary_resources",
        "name": "CP-SAT 共享副资源联合约束",
        "domain": "排产求解器",
        "description": "在排产求解器中启用模具/治具/班组人力共享池（AddCumulative）约束，杜绝撞模撞人。",
    },
    {
        "key": "cap_periodic_reset",
        "name": "连续运行周期强制重置",
        "domain": "排产求解器",
        "description": "同产线连续运行达到阈值时长后自动插入维护/清洗重置窗（CIP/清模/钢网擦洗）。",
    },
    {
        "key": "cap_campaign_lot",
        "name": "最小连续批量与换产归集",
        "domain": "排产求解器",
        "description": "优先归集同属性工单并惩罚碎单频繁换型，平衡开机损耗与交期。",
    },
    {
        "key": "cap_allocation",
        "name": "缺货保供与客户配额 (Allocation)",
        "domain": "供需与承诺",
        "description": "旺季或紧产能缺货时，按渠道/客户优先级与保供比例自动分配 ATP 承诺量，防止先到先得抢光大客户库存。",
    },
    {
        "key": "cap_multilevel_bom",
        "name": "多级 BOM 展算与替代料齐套",
        "domain": "排产与齐套",
        "description": "沿成品→半成品→原料多级展算并冲减半成品库存，主料缺口时自动匹配替代料核算成本与交期并一键解锁工单。",
    },
]

INDUSTRY_PACKS: dict[str, dict[str, Any]] = {
    "fmcg_food": {
        "pack_id": "fmcg_food",
        "label": "食品饮料快消",
        "short_label": "食品快消",
        "description": "适用于糖果、烘焙、饮料、坚果、乳品等强效期、强节令、高换型清洗频率的 MTS/MTO 制造企业。",
        "calendar_profile": "cn_fmcg_retail",
        "default_uom": {
            "base_uom": "箱",
            "base_unit": "箱",
            "scale_uom": "万箱",
            "scale_divisor": 10000,
            "currency_symbol": "¥",
            "currency_scale_label": "万元",
            "truck_uom_label": "箱/车",
        },
        "default_capabilities": {
            "cap_transit_drp": True,
            "cap_lot_lifecycle": True,
            "cap_release_gate": True,
            "cap_soft_peg": True,
            "cap_execution_loop": True,
            "cap_secondary_resources": True,
            "cap_periodic_reset": True,
            "cap_campaign_lot": True,
            "cap_allocation": True,
            "cap_multilevel_bom": True,
        },
        "default_params": {
            "release_gate_hours": 48,
            "periodic_reset_interval_hours": 12,
            "periodic_reset_duration_hours": 1.0,
            "soft_peg_ttl_hours": 24,
            "mold_pool_capacity": 4,
            "crew_pool_capacity": 24,
        },
        "pack_blueprint": {
            "objects": ["SKU 成品", "原辅料与包材批次", "车间产线", "区域分仓", "客户/渠道"],
            "process_templates": ["前道调制/烘焙", "冷却/QA 微生物放行静置", "自动包装与礼盒装盒"],
            "constraint_templates": ["物料齐套硬约束", "FEFO 保质期允收", "模具并发软约束", "过敏原 CIP 深洗"],
            "event_templates": ["春节", "元旦", "端午", "618", "中秋", "国庆", "双11"],
            "report_sets": ["经营总览大盘", "产销平衡表", "库存效期齐套表", "14天APS甘特图", "四部门偏差记分卡"],
            "role_templates": ["管理层", "需求计划员", "排程主管", "数据管理员"],
        },
        "terminology": {
            "periodic_reset": "CIP 强制清洗",
            "release_gate": "QA 微生物放行",
            "lot_lifecycle": "批次效期 FEFO",
            "channel_eligibility": "渠道保质期允收",
            "workshop_suffix": "包装生产车间",
            "changeover_clean": "过敏原/口味换产清洗",
            "kitting_order": "礼盒装/拆装返工",
            "intel_radar_subtitle": "原料价格、冷链物流、食品安全监管与节令消费异动",
            "equiv_unit_label": "等效箱数",
            "shelf_life_label": "保质期",
            "changeover_label": "CIP 清洗换型",
            "sample_category_hint": "糖果 / 糕点 / 坚果",
            "pack_unit_label": "整托",
            "shortage_label": "包材/原料缺料",
        },
        "intel_queries": [
            ("原料价格", "食品饮料 原料 涨价 成本"),
            ("原料价格", "白砂糖 面粉 棕榈油 奶粉 价格上涨"),
            ("冷链物流", "冷链物流 食品 运输 受阻"),
            ("政策监管", "食品安全 监管 政策 标准"),
            ("节令消费", "春节 年货 食品 消费 动销"),
            ("竞品动态", "饮料 零食 烘焙 新品 降价 促销"),
        ],
        "intel_keywords": [
            "食品", "饮料", "零食", "糖果", "糕点", "烘焙", "坚果", "乳制", "快消",
            "年货", "冷链", "白砂糖", "面粉", "棕榈油", "礼盒", "商超", "食安",
        ],
        "ai_starter_prompts": {
            "/": [
                "未来 8 周产销供需缺口多少？哪一周瓶颈最紧？",
                "本周期销售、计划、采购、制造四部门偏差归因如何？",
            ],
            "/demand": [
                "近期哪些 SKU 预测偏差偏高？人工调数的净 FVA 贡献是多少？",
                "如果大促提前一周启动，共识需求和净需求会怎么变化？",
            ],
            "/sop": [
                "当前有哪些未放行（QA Hold）批次和临期高风险批次？",
                "哪些调拨在途单即将到仓？哪些缺料工单可启用替代料解锁？",
            ],
            "/aps": [
                "当前红灯异常工单的真正根因和可执行解法是什么？",
                "哪些产线实际节拍偏离标准节拍，建议立即校准并滚动重排？",
            ],
            "/mps": [
                "未来 8 周各主产线（含 L10–L12）产能负荷与净缺口分布如何？",
                "将 SKU-1001 下周预测上调 20% 并模拟影响",
            ],
            "/inventory": [
                "全网六仓当前缺货高风险 SKU 与临期预警批次有哪些？",
                "哪些缺料工单可一键启用替代料解锁排产？",
            ],
            "/decisions": [
                "今日待拍板异常决策清单中，优先处理哪几项能最快拉升 OTIF？",
                "汇总本周期跨部门偏差归因与高优先级整改动作",
            ],
        },
    },
    "discrete_mfg": {
        "pack_id": "discrete_mfg",
        "label": "通用离散 / 3C 电子",
        "short_label": "离散制造",
        "description": "适用于 3C 电子、小家电、汽配、机械装配等强 BOM 齐套、治具/测试机台共享、ECN 换版频繁的制造企业。",
        "calendar_profile": "cn_industrial_b2b",
        "default_uom": {
            "base_uom": "件",
            "base_unit": "件",
            "scale_uom": "万件",
            "scale_divisor": 10000,
            "currency_symbol": "¥",
            "currency_scale_label": "万元",
            "truck_uom_label": "件/车",
        },
        "default_capabilities": {
            "cap_transit_drp": True,
            "cap_lot_lifecycle": False,
            "cap_release_gate": True,
            "cap_soft_peg": True,
            "cap_execution_loop": True,
            "cap_secondary_resources": True,
            "cap_periodic_reset": True,
            "cap_campaign_lot": True,
            "cap_allocation": True,
            "cap_multilevel_bom": True,
        },
        "default_params": {
            "release_gate_hours": 12,
            "periodic_reset_interval_hours": 16,
            "periodic_reset_duration_hours": 0.5,
            "soft_peg_ttl_hours": 24,
            "mold_pool_capacity": 6,
            "crew_pool_capacity": 32,
        },
        "pack_blueprint": {
            "objects": ["整机/模组 SKU", "ECN 版本物料", "SMT/总装线", "VMI/成品仓", "B2B 客户"],
            "process_templates": ["SMT/成型", "老化测试与 OQC 放行", "总装联调与包装"],
            "constraint_templates": ["多级 BOM 齐套", "治具/测试机台共享池", "ECN 切换约束", "库龄管控"],
            "event_templates": ["新品发布", "季度备货", "大客户集中交付", "618", "双11"],
            "report_sets": ["经营总览", "MPS/ATP 承诺表", "长周期缺料看板", "车间排程甘特图", "执行达成记分卡"],
            "role_templates": ["管理层", "需求计划员", "排程主管", "数据管理员"],
        },
        "terminology": {
            "periodic_reset": "治具/钢网周期校准",
            "release_gate": "老化测试与 OQC 放行",
            "lot_lifecycle": "库龄与潮敏件管控",
            "channel_eligibility": "客户出货库龄准入",
            "workshop_suffix": "总装制造车间",
            "changeover_clean": "换线调机与首件检验",
            "kitting_order": "整机套装拼装/返工",
            "intel_radar_subtitle": "核心芯片/元器件交期、大宗铜铝价格、海运运价与合规新规",
            "equiv_unit_label": "等效件数",
            "shelf_life_label": "库龄与质保期",
            "changeover_label": "换模 / 贴片换线",
            "sample_category_hint": "核心模组 / 结构件 / 整机",
            "pack_unit_label": "标准箱/托",
            "shortage_label": "IC/结构件缺料",
        },
        "intel_queries": [
            ("核心器件", "芯片 半导体 元器件 缺货 交期 涨价"),
            ("大宗材料", "铜价 铝价 钢材 工程塑料 价格波动"),
            ("国际物流", "海运 集装箱 运价 港口 拥堵"),
            ("合规政策", "出口 关税 RoHS 碳足迹 制造 政策"),
        ],
        "intel_keywords": [
            "芯片", "半导体", "元器件", "PCB", "铜", "铝", "钢材", "海运",
            "关税", "汽配", "电子", "家电", "电池", "治具", "交期", "涨价",
        ],
        "ai_starter_prompts": {
            "/": [
                "未来 8 周总装产能与需求缺口是多少件？瓶颈在哪个车间？",
                "本周期四部门偏差记分卡中，缺料与计划抖动各占多大影响？",
            ],
            "/demand": [
                "近期哪些主力机型需求波动最大？预测误差来源是什么？",
                "大客户临时追加紧急交付，对未来 4 周净需求影响几何？",
            ],
            "/sop": [
                "哪些长周期关键物料存在齐套缺口？启用替代料能解锁几张工单？",
                "当前各分仓在途调拨与可用现货分布是否均衡？",
            ],
            "/aps": [
                "当前有哪些工单受治具/人力副资源或物料 ETA 约束延期？",
                "哪些产线实际节拍与标准节拍偏差超过 5%，建议校准重排？",
            ],
            "/mps": [
                "未来 8 周总装与 SMT 产线负荷缺口集中在哪些周次？",
                "将 SKU-1001 下周预测上调 20% 并模拟影响",
            ],
            "/inventory": [
                "哪些核心元器件存在齐套缺口？替代料可释放多少张工单？",
                "当前各分仓库龄超期与安全库存预警明细是什么？",
            ],
            "/decisions": [
                "今日待拍板异常中，哪些缺料或治具冲突影响大客户交付？",
                "汇总本周期供应、排产与制造执行偏差归因",
            ],
        },
    },
    "process_chem": {
        "pack_id": "process_chem",
        "label": "流程化工 / 注塑成型",
        "short_label": "流程化工",
        "description": "适用于精细化工、涂料、注塑、新材料等强调连续炉次/釜次、浅到深色换料清洗、固化静置与吨位核算的企业。",
        "calendar_profile": "cn_industrial_b2b",
        "default_uom": {
            "base_uom": "吨",
            "base_unit": "吨",
            "scale_uom": "千吨",
            "scale_divisor": 1000,
            "currency_symbol": "¥",
            "currency_scale_label": "万元",
            "truck_uom_label": "吨/车",
        },
        "default_capabilities": {
            "cap_transit_drp": True,
            "cap_lot_lifecycle": True,
            "cap_release_gate": True,
            "cap_soft_peg": True,
            "cap_execution_loop": True,
            "cap_secondary_resources": True,
            "cap_periodic_reset": True,
            "cap_campaign_lot": True,
            "cap_allocation": True,
            "cap_multilevel_bom": True,
        },
        "default_params": {
            "release_gate_hours": 24,
            "periodic_reset_interval_hours": 24,
            "periodic_reset_duration_hours": 1.5,
            "soft_peg_ttl_hours": 48,
            "mold_pool_capacity": 5,
            "crew_pool_capacity": 20,
        },
        "pack_blueprint": {
            "objects": ["牌号/配方 SKU", "单体/助剂批次", "反应釜/成型机", "储罐/危化仓", "工业客户"],
            "process_templates": ["配料投釜/聚合", "化验放行与固化静置", "分装灌装/造粒"],
            "constraint_templates": ["浅到深换色洗釜", "连续炉次最小批量", "活性保质期约束", "罐容暂存约束"],
            "event_templates": ["年度检修", "旺季备料", "原料调价窗口", "国庆"],
            "report_sets": ["装置负荷大盘", "牌号产销平衡", "储罐库存与活性期", "连续炉次排程", "能耗与洗釜损耗"],
            "role_templates": ["管理层", "需求计划员", "排程主管", "数据管理员"],
        },
        "terminology": {
            "periodic_reset": "反应釜/模具周期清洗",
            "release_gate": "化验放行与固化静置",
            "lot_lifecycle": "批次保质与活性期",
            "channel_eligibility": "客户批次指标准入",
            "workshop_suffix": "成型/反应车间",
            "changeover_clean": "浅到深换色/洗釜换型",
            "kitting_order": "分装/复配返工",
            "intel_radar_subtitle": "石化原料、树脂单体价格、危化品运力与环保能耗政策",
            "equiv_unit_label": "等效吨数",
            "shelf_life_label": "活性保质期",
            "changeover_label": "浅到深换色/洗釜",
            "sample_category_hint": "通用树脂 / 改性母粒 / 助剂",
            "pack_unit_label": "整槽/整吨袋",
            "shortage_label": "单体/助剂缺料",
        },
        "intel_queries": [
            ("石化原料", "化工 原料 树脂 原油 乙烯 涨价"),
            ("危化物流", "危化品 运输 物流 限行 运价"),
            ("环保安全", "化工 环保 限产 能耗 双控 政策"),
        ],
        "intel_keywords": [
            "化工", "树脂", "原油", "塑料", "注塑", "溶剂", "涂料", "反应釜",
            "危化", "环保", "限产", "能耗", "吨", "涨价", "检修",
        ],
        "ai_starter_prompts": {
            "/": [
                "未来 8 周主装置负荷与订单需求缺口是多少吨？",
                "本周期产销偏差归因中，非计划检修和缺料各自影响多少产出？",
            ],
            "/demand": [
                "哪些牌号的需求预测偏差最大？如何优化下月滚动共识？",
                "下游大客户集中提货会对未来 4 周净需求造成多大冲击？",
            ],
            "/sop": [
                "当前有哪些待化验放行（Release Gate）的批次即将解锁？",
                "各储罐/分仓的在途调拨与安全库存水位是否健康？",
            ],
            "/aps": [
                "如何合并同色系/同配方连续炉次，减少洗釜换型损失？",
                "哪些产线实际收率与节拍偏离标准，建议立即校准重排？",
            ],
            "/mps": [
                "未来 8 周主装置负荷与各牌号需求缺口是多少吨？",
                "将 SKU-1001 下周预测上调 20% 并模拟影响",
            ],
            "/inventory": [
                "当前储罐/分仓安全库存水位与待化验放行批次分布如何？",
                "哪些单体/助剂缺口阻塞了近两周连续炉次排产？",
            ],
            "/decisions": [
                "今日待拍板异常中，非计划检修和缺料各自影响多少产出？",
                "汇总本周期洗釜换型损耗与跨部门偏差归因",
            ],
        },
    },
}

_KV_ACTIVE_PACK = "v126_active_industry_pack"
_KV_CAP_OVERRIDES = "v126_capability_overrides"
_KV_UOM_OVERRIDES = "v126_uom_overrides"
_KV_CUSTOM_INTEL = "v126_custom_intel_keywords"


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


def _infer_pack_from_enterprise(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute("SELECT industry_tpl FROM enterprise_config WHERE id = 1").fetchone()
        tpl = str(row["industry_tpl"] or "") if row else ""
    except Exception:
        tpl = ""
    if any(k in tpl for k in ("电子", "离散", "汽配", "装配", "3C", "机械")):
        return "discrete_mfg"
    if any(k in tpl for k in ("化工", "流程", "注塑", "材料", "塑胶")):
        return "process_chem"
    return "fmcg_food"


def get_active_pack_id(conn: sqlite3.Connection) -> str:
    saved = _kv_get(conn, _KV_ACTIVE_PACK)
    if isinstance(saved, str) and saved in INDUSTRY_PACKS:
        return saved
    return _infer_pack_from_enterprise(conn)


def get_platform_capabilities(conn: sqlite3.Connection) -> dict[str, Any]:
    """返回当前生效的行业包、全部 8 项能力开关、计量单位配置、术语词典与可选行业包列表。"""
    pack_id = get_active_pack_id(conn)
    pack = INDUSTRY_PACKS[pack_id]
    cap_overrides = _kv_get(conn, _KV_CAP_OVERRIDES, {})
    uom_overrides = _kv_get(conn, _KV_UOM_OVERRIDES, {})
    custom_intel = _kv_get(conn, _KV_CUSTOM_INTEL, [])

    capabilities = dict(pack["default_capabilities"])
    if isinstance(cap_overrides, dict):
        for k, v in cap_overrides.items():
            if k in capabilities:
                capabilities[k] = bool(v)

    uom = dict(pack["default_uom"])
    if isinstance(uom_overrides, dict):
        for k in ("base_uom", "base_unit", "scale_uom", "scale_divisor", "rate_uom", "currency_symbol", "currency_scale_label", "currency_unit", "truck_uom_label"):
            if k in uom_overrides and uom_overrides[k] not in (None, ""):
                uom[k] = uom_overrides[k]
    if "base_unit" in uom and uom["base_unit"] and "base_uom" not in (uom_overrides or {}):
        uom["base_uom"] = uom["base_unit"]
    uom["base_unit"] = uom.get("base_uom", "箱")
    uom.setdefault("rate_uom", f"{uom.get('base_uom', '箱')}/h")
    uom.setdefault("currency_unit", uom.get("currency_scale_label", "万元"))

    catalog_enriched = [
        {
            "key": c["key"],
            "name": c["name"],
            "label": c["name"],
            "domain": c["domain"],
            "category": c["domain"],
            "description": c["description"],
        }
        for c in CAPABILITY_CATALOG
    ]

    return {
        "active_pack_id": pack_id,
        "active_pack": {
            "pack_id": pack_id,
            "name": pack["label"],
            "label": pack["label"],
            "short_label": pack["short_label"],
            "description": pack["description"],
            "base_unit": uom["base_unit"],
        },
        "pack_label": pack["label"],
        "pack_short_label": pack["short_label"],
        "pack_description": pack["description"],
        "base_unit": uom["base_unit"],
        "radar_title": f"行业情报雷达 · {pack['label']}",
        "radar_subtitle": pack["terminology"].get("intel_radar_subtitle", ""),
        "calendar_profile": pack["calendar_profile"],
        "capabilities": capabilities,
        "capability_catalog": catalog_enriched,
        "uom": uom,
        "params": dict(pack["default_params"]),
        "pack_blueprint": dict(pack.get("pack_blueprint") or {}),
        "terminology": dict(pack["terminology"]),
        "intel_queries": list(pack["intel_queries"]),
        "intel_keywords": list(pack["intel_keywords"]) + [str(x) for x in (custom_intel or []) if str(x).strip()],
        "custom_intel_keywords": [str(x) for x in (custom_intel or []) if str(x).strip()],
        "ai_starter_prompts": dict(pack["ai_starter_prompts"]),
        "available_packs": [
            {
                "pack_id": p["pack_id"],
                "name": p["label"],
                "label": p["label"],
                "short_label": p["short_label"],
                "description": p["description"],
                "default_uom": p["default_uom"],
                "enabled_count": sum(1 for v in p["default_capabilities"].values() if v),
            }
            for p in INDUSTRY_PACKS.values()
        ],
    }


def is_capability_enabled(conn: sqlite3.Connection, cap_key: str) -> bool:
    return bool(get_platform_capabilities(conn)["capabilities"].get(cap_key, False))


def switch_industry_pack(
    conn: sqlite3.Connection,
    *,
    pack_id: str,
    actor: str = "系统管理员",
    reset_overrides: bool = True,
) -> dict[str, Any]:
    if pack_id not in INDUSTRY_PACKS:
        raise ValueError(f"不支持的行业包：{pack_id}（可选：{', '.join(INDUSTRY_PACKS.keys())}）")
    prev_id = get_active_pack_id(conn)
    pack = INDUSTRY_PACKS[pack_id]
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
        conn,
        actor=actor,
        action_type="切换行业配置包",
        target_obj=pack_id,
        before_val=prev_id,
        after_val=f"{pack_id} ({pack['label']})",
        approval_status="已生效",
        notes="热切换行业包并联动刷新能力开关、单位体系、术语词典与情报订阅",
    )
    return get_platform_capabilities(conn)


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
        for k in ("base_uom", "scale_uom", "scale_divisor", "currency_symbol", "currency_scale_label", "truck_uom_label"):
            if k in uom and uom[k] not in (None, ""):
                cur_u[k] = uom[k]
        _kv_set(conn, _KV_UOM_OVERRIDES, cur_u)

    if custom_intel_keywords is not None:
        cleaned = [str(x).strip() for x in custom_intel_keywords if str(x).strip()][:30]
        _kv_set(conn, _KV_CUSTOM_INTEL, cleaned)

    append_audit(
        conn,
        actor=actor,
        action_type="更新可插拔能力配置",
        target_obj="platform_capabilities",
        before_val="",
        after_val=json.dumps({"capabilities": capabilities, "uom": uom}, ensure_ascii=False)[:240],
        approval_status="已生效",
        notes="运行时动态调整插件能力开关或计量单位配置",
    )
    return get_platform_capabilities(conn)
