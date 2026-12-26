"""有限排产可配置编排层 + AI 编排引擎 + 人工审核与知识库经验沉淀闭环。

架构原则：
1. 编排层插件化：企业可自行启停、调序、改参 8 个标准排产算子，并保存企业专属排产剧本；
2. 确定性硬护栏：缺料不排产（KB-010）算子锁定不可关闭，全部排产工时/交期/CIP 清洗由 aps.solve_with_operators 精确计算；
3. AI 编排过程：AI 读取启用算子 + 选中剧本 + 知识库生效规则 + SKU 画像风险 + 人工自然语言意图 -> 输出算子补丁与白盒编排回执 -> 生成「待人工审核」草案与影子对比；
4. 经验沉淀飞轮：计划员审核时可「批准下发」「退回并沉淀经验为 KB 规则重排新版」或「驳回」，实现越用越懂厂。
"""

from __future__ import annotations

import copy
import json
import re
import sqlite3
from typing import Any

from backend.app.core import llm_client
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import aps as aps_service
from backend.app.services import snapshots as snapshot_service

DEFAULT_OPERATORS: list[dict[str, Any]] = [
    {
        "op_id": "op_kitting_gate",
        "name": "物料齐套硬闸",
        "stage": "前置硬闸",
        "description": "硬护栏（KB-010）：缺料工单强制转入待排队列，防止空转停线。不可关闭。",
        "is_enabled": 1,
        "is_locked": 1,
        "seq_order": 10,
        "params": {"max_gap_ratio": 0.2},
        "kb_binding": "KB-010",
    },
    {
        "op_id": "op_freeze_lock",
        "name": "冻结期工单锁",
        "stage": "前置硬闸",
        "description": "锁定未来 48 小时内已下发冻结工单（KB-014），不被后续重排或插单挤压。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 20,
        "params": {"freeze_hours": 48},
        "kb_binding": "KB-014",
    },
    {
        "op_id": "op_profile_priority",
        "name": "SKU画像低库存提权",
        "stage": "优先级与队列",
        "description": "读取成品库存周转与 SKU 画像风险，周转低于阈值或指定的 SKU/工单自动提权优先排产。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 30,
        "params": {"coverage_threshold_weeks": 1.5, "boosted_skus": [], "boosted_mos": []},
        "kb_binding": "SKU画像",
    },
    {
        "op_id": "op_family_cluster",
        "name": "同族/同SKU聚类降换线",
        "stage": "工艺与换线",
        "description": "在满足前置硬闸后，把同 SKU 工单尽量连续归集排产，压缩换模与清洗工时。",
        "is_enabled": 0,
        "is_locked": 0,
        "seq_order": 40,
        "params": {"cluster_by": "sku"},
        "kb_binding": "换线矩阵",
    },
    {
        "op_id": "op_allergen_cip",
        "name": "过敏原/乳制品 CIP 清洗隔离",
        "stage": "工艺与换线",
        "description": "食品合规工艺算子：识别含花生/坚果/乳制品工单，支持尾排隔离并在过敏原切回非过敏原时插入 CIP 深度清洗窗。",
        "is_enabled": 0,
        "is_locked": 0,
        "seq_order": 50,
        "params": {
            "keywords": ["坚果", "花生", "乳", "奶", "杏仁", "核桃"],
            "push_to_end": True,
            "cip_duration_min": 45,
            "cip_on_allergen_switch": False,
        },
        "kb_binding": "食品合规",
    },
    {
        "op_id": "op_overtime_policy",
        "name": "弹性班次与禁加班产线",
        "stage": "产能与班次",
        "description": "控制每日班后加班上限与周末加班开关，支持按产线维度配置禁止加班黑名单（如 L2 禁加班）。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 60,
        "params": {"daily_ot_cap_h": 2.0, "allow_weekend_ot": True, "weekend_ot_cap_h": 4.0, "banned_lines": []},
        "kb_binding": "产能约束",
    },
    {
        "op_id": "op_maintenance_buffer",
        "name": "预防性设备保养缓冲",
        "stage": "产能与班次",
        "description": "在指定产线或全厂周可用工时中预留预防性维护/点检安全缓冲，降低计划漂移风险。",
        "is_enabled": 0,
        "is_locked": 0,
        "seq_order": 70,
        "params": {"buffer_hours_per_line": 2.0, "target_lines": []},
        "kb_binding": "设备保养",
    },
    {
        "op_id": "op_due_setup_balance",
        "name": "交期/换线/成本目标权重",
        "stage": "目标权衡",
        "description": "配置有限排产求解器的多目标权重配比，用于平衡准时交付率、换线效率与加班成本。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 80,
        "params": {"due_weight": 0.6, "setup_weight": 0.25, "cost_weight": 0.15},
        "kb_binding": "多目标权重",
    },
    {
        "op_id": "op_dynamic_atp_window",
        "name": "在途物料 ETA 动态齐套时间窗（ATP）",
        "stage": "前置硬闸",
        "description": "对在途采购本周内可到料补齐的缺料工单，自动按预计到货日解锁排程（真无在途的仍由 KB-010 严拦）。",
        "is_enabled": 0,
        "is_locked": 0,
        "seq_order": 15,
        "params": {"allow_in_week_eta": True},
        "kb_binding": "ATP/CTP齐套",
    },
    {
        "op_id": "op_alt_line_routing",
        "name": "主/备产线跨线自动分流",
        "stage": "产能与班次",
        "description": "当瓶颈主产线溢出或被禁加班时，自动把非冻结工单分流至兼容备选产线（带效率折损系数）以消除排不下。",
        "is_enabled": 0,
        "is_locked": 0,
        "seq_order": 65,
        "params": {"efficiency_factor": 0.88, "routing_map": {"L4": ["L2", "L1"], "L2": ["L5", "L1"], "L3": ["L6"], "L5": ["L2"]}},
        "kb_binding": "跨线路由",
    },
    {
        "op_id": "op_local_search_opt",
        "name": "两阶段局部邻域数学寻优",
        "stage": "目标权衡",
        "description": "在启发式初解基础上执行成对交换局部寻优，在严守冻结锁与过敏原隔离前提下联合压降换线工时与延期单数。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 90,
        "params": {"max_rounds": 4},
        "kb_binding": "数学寻优",
    },
    {
        "op_id": "op_secondary_resource",
        "name": "共享班组/模具二次资源约束",
        "stage": "产能与班次",
        "description": "限制多条共享包装班组或礼盒模具的产线在同一天并行工时上限，避免人手或模具冲突。",
        "is_enabled": 0,
        "is_locked": 0,
        "seq_order": 75,
        "params": {"shared_lines": ["L1", "L2", "L4"], "daily_shared_cap_h": 18.0},
        "kb_binding": "二次资源",
    },
    {
        "op_id": "op_cpsat_solver",
        "name": "OR-Tools CP-SAT 工业级数学求解器",
        "stage": "目标权衡",
        "description": "调用 Google OR-Tools CP-SAT 约束规划求解器，在限时内联合寻优非对称换线与交期延期（超时自动无缝回退）。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 95,
        "params": {"time_limit_sec": 2.5},
        "kb_binding": "工业求解器",
    },
    {
        "op_id": "op_multi_stage_routing",
        "name": "多工序前后衔接与非对称换线矩阵",
        "stage": "工艺与换线",
        "description": "强制前道半成品完工并静置冷却后再开后道包装线，同时按 SKU 级非对称矩阵精确计算换线与 CIP 耗时。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 55,
        "params": {"enforce_precedence": True, "use_asymmetric_setup": True},
        "kb_binding": "多工序工艺",
    },
]

DEFAULT_PLAYBOOKS: list[dict[str, Any]] = [
    {
        "playbook_id": "PB-SPRINT",
        "name": "交期冲刺剧本（大促/旺季保供）",
        "description": "优先保交期与低周转爆品，开启每日 +2h 弹性加班，关闭强制同族聚类以抢交付窗口。",
        "is_builtin": 1,
        "operator_overrides": {
            "op_profile_priority": {"enabled": True, "params": {"coverage_threshold_weeks": 2.0}},
            "op_family_cluster": {"enabled": False},
            "op_allergen_cip": {"enabled": False},
            "op_overtime_policy": {"enabled": True, "params": {"daily_ot_cap_h": 2.0}},
            "op_maintenance_buffer": {"enabled": False},
            "op_due_setup_balance": {"enabled": True, "params": {"due_weight": 0.75, "setup_weight": 0.15, "cost_weight": 0.1}},
        },
        "created_by": "系统预置",
    },
    {
        "playbook_id": "PB-LEAN",
        "name": "日常精益省换线剧本（降本增效）",
        "description": "严控加班费用（默认零加班），开启同 SKU 聚类归集，大幅压缩换线次数与工时损耗。",
        "is_builtin": 1,
        "operator_overrides": {
            "op_profile_priority": {"enabled": False},
            "op_family_cluster": {"enabled": True, "params": {"cluster_by": "sku"}},
            "op_allergen_cip": {"enabled": False},
            "op_overtime_policy": {"enabled": False, "params": {"daily_ot_cap_h": 0.0}},
            "op_maintenance_buffer": {"enabled": False},
            "op_due_setup_balance": {"enabled": True, "params": {"due_weight": 0.2, "setup_weight": 0.65, "cost_weight": 0.15}},
        },
        "created_by": "系统预置",
    },
    {
        "playbook_id": "PB-FOOD-CIP",
        "name": "食品合规防清洗剧本（CIP隔离）",
        "description": "食品工厂专用：自动识别花生/坚果/乳酸菌等过敏原与菌种工单并尾排隔离，强制检查 45 分钟 CIP 深度清洗并预留 1.5h 维护缓冲。",
        "is_builtin": 1,
        "operator_overrides": {
            "op_profile_priority": {"enabled": True, "params": {"coverage_threshold_weeks": 1.5}},
            "op_family_cluster": {"enabled": True, "params": {"cluster_by": "sku"}},
            "op_allergen_cip": {
                "enabled": True,
                "params": {
                    "keywords": ["坚果", "花生", "乳", "奶", "杏仁", "核桃"],
                    "push_to_end": True,
                    "cip_duration_min": 45,
                    "cip_on_allergen_switch": True,
                },
            },
            "op_overtime_policy": {"enabled": True, "params": {"daily_ot_cap_h": 2.0}},
            "op_maintenance_buffer": {"enabled": True, "params": {"buffer_hours_per_line": 1.5, "target_lines": []}},
            "op_due_setup_balance": {"enabled": True, "params": {"due_weight": 0.5, "setup_weight": 0.35, "cost_weight": 0.15}},
        },
        "created_by": "系统预置",
    },
]


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return copy.deepcopy(default)
    try:
        return json.loads(raw)
    except Exception:
        return copy.deepcopy(default)


def ensure_aps_orchestration_seeded(conn: sqlite3.Connection) -> None:
    """幂等初始化 8 个默认排产算子与 3 个内置企业剧本。"""
    from backend.app.db.cache import is_readonly_conn

    if is_readonly_conn(conn):
        return
    ts = now_iso()
    for op in DEFAULT_OPERATORS:
        exists = conn.execute(
            "SELECT 1 FROM aps_orchestration_operators WHERE op_id = ?",
            (op["op_id"],),
        ).fetchone()
        if not exists:
            conn.execute(
                """
                INSERT INTO aps_orchestration_operators
                (op_id, name, stage, description, is_enabled, is_locked, seq_order, params_json, kb_binding, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    op["op_id"],
                    op["name"],
                    op["stage"],
                    op["description"],
                    int(op["is_enabled"]),
                    int(op["is_locked"]),
                    int(op["seq_order"]),
                    json.dumps(op["params"], ensure_ascii=False),
                    op["kb_binding"],
                    ts,
                ),
            )
    for pb in DEFAULT_PLAYBOOKS:
        exists = conn.execute(
            "SELECT 1 FROM aps_playbooks WHERE playbook_id = ?",
            (pb["playbook_id"],),
        ).fetchone()
        if not exists:
            conn.execute(
                """
                INSERT INTO aps_playbooks
                (playbook_id, name, description, is_builtin, operator_overrides_json, created_by, created_at)
                VALUES (?,?,?,?,?,?,?)
                """,
                (
                    pb["playbook_id"],
                    pb["name"],
                    pb["description"],
                    int(pb["is_builtin"]),
                    json.dumps(pb["operator_overrides"], ensure_ascii=False),
                    pb["created_by"],
                    ts,
                ),
            )


def _list_operators(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM aps_orchestration_operators ORDER BY seq_order ASC, op_id ASC"
    ).fetchall()
    result: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["is_enabled"] = bool(d["is_enabled"])
        d["is_locked"] = bool(d["is_locked"])
        d["params"] = _safe_json_loads(d.pop("params_json", "{}"), {})
        result.append(d)
    return result


def _list_playbooks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM aps_playbooks ORDER BY is_builtin DESC, created_at DESC"
    ).fetchall()
    result: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["is_builtin"] = bool(d["is_builtin"])
        d["operator_overrides"] = _safe_json_loads(d.pop("operator_overrides_json", "{}"), {})
        result.append(d)
    return result


def _hydrate_draft(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    d["operator_plan"] = _safe_json_loads(d.pop("operator_plan_json", "{}"), {})
    d["matched_rules"] = _safe_json_loads(d.pop("matched_rules_json", "[]"), [])
    d["trace"] = _safe_json_loads(d.pop("trace_json", "[]"), [])
    d["shadow_diff"] = _safe_json_loads(d.pop("shadow_diff_json", "{}"), {})
    d["result_plan"] = _safe_json_loads(d.pop("result_plan_json", "{}"), {})
    return d


NON_APS_CATEGORIES = {
    "数据质量", "数据清洗", "清洗", "因子", "预测", "需求事件", "需求预测", "价格", "库存", "主数据",
}
NON_APS_TEXT_MARKERS = (
    "清洗第", "箱件换算", "单位换算", "3σ", "红冲", "高温因子", "脉冲", "断货还原", "断货需求还原",
    "去重", "缺失值", "同比", "Global-LGBM", "Top-2", "滚动回测", "回测", "P90", "安全缓冲系数",
    "单品预测", "预测模型", "大促高峰",
)
STRICT_APS_KEYWORDS = (
    "缺料不排", "冻结期", "加班", "CIP", "过敏原", "换线", "跨线", "分流", "保养缓冲", "维护缓冲", "共享班组", "排产", "优先保供",
)
LOCKED_SAFETY_RULE_IDS = {"KB-010", "KB-014"}


def _line_name_map(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT line_code, line_name, category FROM production_lines").fetchall()
    out: dict[str, str] = {}
    for r in rows:
        code = str(r["line_code"]).upper()
        raw_name = str(r["line_name"] or code).strip()
        # 去掉前导 "L1 " / "L4 " 等内部编号，对外统一呈现纯中文业务产线名（如 "礼盒线"）
        clean_name = re.sub(r"^L\d+\s*", "", raw_name, flags=re.I).strip() or raw_name
        out[code] = clean_name
    return out


def _humanize_text(text: str, line_map: dict[str, str]) -> str:
    """将面向业务用户的文本中的产线内部代码与术语替换为易懂的中文业务表述。"""
    s = str(text or "").strip()
    if not s:
        return ""
    for code, name in sorted(line_map.items(), key=lambda kv: -len(kv[0])):
        s = re.sub(rf"(?<![A-Za-z0-9]){re.escape(code)}(?:\s*{re.escape(name)}|线)?(?![A-Za-z0-9])", name, s, flags=re.I)
    s = s.replace("CIP深度清洗", "防过敏深度清洗").replace("CIP清洗", "深度清洗").replace("CIP", "深度清洗")
    s = s.replace("深度清洗 清洗", "深度清洗").replace("深度清洗 算子", "规矩").replace("算子", "规矩")
    s = s.replace("ATP/CTP", "在途到料").replace("ATP", "在途到料")
    s = s.replace("SKU画像", "商品特征").replace("KB规则", "工厂规矩")
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def _is_aps_rule_row(d: dict[str, Any]) -> bool:
    """严格筛选仅属于智能排产的规则，彻底杜绝数据清洗与预测因子规则串台。"""
    rid = str(d.get("rule_id") or "")
    if rid in LOCKED_SAFETY_RULE_IDS:
        return True
    cat = str(d.get("category") or "").strip()
    if cat in NON_APS_CATEGORIES:
        return False
    desc_act = f"{d.get('description', '')} {d.get('action', '')}"
    if any(m in desc_act for m in NON_APS_TEXT_MARKERS):
        return False
    if cat in ("排产", "产能", "工艺", "合规", "APS"):
        return True
    return any(k in desc_act for k in STRICT_APS_KEYWORDS)


def _enrich_aps_rule(
    conn: sqlite3.Connection,
    d: dict[str, Any],
    base_plan: dict[str, dict[str, Any]],
    line_map: dict[str, str],
) -> dict[str, Any]:
    rid = str(d.get("rule_id") or "")
    rule_text = f"{d.get('description', '')} {d.get('action', '')}"
    is_locked = rid in LOCKED_SAFETY_RULE_IDS
    if is_locked:
        exec_mode = "auto_enforced"
        plain_effect = "缺料工单自动拦在待排区，绝不虚排上机" if rid == "KB-010" else "近 48 小时已下发工单原地锁死，重排不动"
    else:
        patches, notes = _extract_deterministic_patches(
            rule_text, base_plan, source_label="规则", conn=conn
        )
        if patches:
            exec_mode = "auto_enforced"
            plain_effect = _humanize_text(
                "；".join(n.replace("[规则] ", "") for n in notes),
                line_map,
            )
        else:
            exec_mode = "advisory_only"
            plain_effect = _humanize_text(str(d.get("action") or d.get("description") or ""), line_map)

    src_raw = str(d.get("source") or "工厂经验")
    if "内置" in src_raw or is_locked:
        src_label = "安全底线"
    elif "文档" in src_raw:
        src_label = "制度文档提取"
    elif "手工" in src_raw or "微调" in src_raw:
        src_label = "老师傅调单沉淀"
    else:
        src_label = "排产审核沉淀"

    raw_title = _humanize_text(str(d.get("description") or ""), line_map)
    raw_title = re.sub(r"^有限排产规则确认[：:]\s*", "", raw_title).strip()
    # 若标题被截断在括号/数字中间，优先用更完整清晰的 plain_effect 首句作标题
    if raw_title.endswith(("（", "(", "：", ":")):
        raw_title = plain_effect.split("；")[0][:36]
    elif re.search(r"[（(][^）)]*$", raw_title):
        raw_title = plain_effect.split("；")[0][:36]

    out = dict(d)
    out["plain_title"] = raw_title or plain_effect[:32]
    out["plain_effect"] = plain_effect
    out["execution_mode"] = exec_mode
    out["execution_label"] = "自动生效" if exec_mode == "auto_enforced" else "人工核对提醒"
    out["source_label"] = src_label
    out["is_locked"] = is_locked
    out["can_toggle"] = not is_locked
    return out


def _load_active_aps_kb_rules(conn: sqlite3.Connection, *, include_disabled: bool = False) -> list[dict[str, Any]]:
    if include_disabled:
        rows = conn.execute(
            "SELECT * FROM knowledge_rules WHERE status IN ('生效', '停用') ORDER BY CASE WHEN status='生效' THEN 0 ELSE 1 END, rule_id ASC"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM knowledge_rules WHERE status = '生效' ORDER BY rule_id ASC"
        ).fetchall()
    base_plan = _merge_operator_plan(_list_operators(conn), None)
    line_map = _line_name_map(conn)
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        if _is_aps_rule_row(d):
            out.append(_enrich_aps_rule(conn, d, base_plan, line_map))
    return out


def get_orchestration_studio(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """返回有限排产编排工作台完整视图：算子工具库、企业剧本、历史待审/已审草案、生效排产知识库规则。"""
    ensure_aps_orchestration_seeded(conn)
    operators = _list_operators(conn)
    playbooks = _list_playbooks(conn)
    draft_rows = conn.execute(
        """
        SELECT * FROM aps_draft_runs
        WHERE (? = 'all' OR factory = ? OR factory = 'all')
        ORDER BY created_at DESC, version_no DESC
        LIMIT 12
        """,
        (factory or "all", factory or "all"),
    ).fetchall()
    drafts = [_hydrate_draft(r) for r in draft_rows]
    kb_rules = _load_active_aps_kb_rules(conn)
    return {
        "operators": operators,
        "playbooks": playbooks,
        "drafts": drafts,
        "active_aps_kb_rules": kb_rules,
    }


def update_operator(
    conn: sqlite3.Connection,
    *,
    op_id: str,
    is_enabled: bool | None = None,
    seq_order: int | None = None,
    params: dict[str, Any] | None = None,
    actor: str = "计划主管",
) -> dict[str, Any]:
    """企业自助配置算子开关、顺序与参数（保护锁定硬护栏不可关闭）。"""
    ensure_aps_orchestration_seeded(conn)
    row = conn.execute("SELECT * FROM aps_orchestration_operators WHERE op_id = ?", (op_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到排产算子：{op_id}")

    cur_enabled = bool(row["is_enabled"])
    cur_locked = bool(row["is_locked"])
    cur_seq = int(row["seq_order"])
    cur_params = _safe_json_loads(row["params_json"], {})

    if cur_locked and is_enabled is False:
        raise ValueError(f"算子「{row['name']}」为企业安全硬护栏（{row['kb_binding']}），禁止关闭")

    new_enabled = cur_enabled if is_enabled is None else bool(is_enabled)
    new_seq = cur_seq if seq_order is None else int(seq_order)
    merged_params = copy.deepcopy(cur_params)
    if isinstance(params, dict):
        merged_params.update(params)

    conn.execute(
        """
        UPDATE aps_orchestration_operators
        SET is_enabled = ?, seq_order = ?, params_json = ?, updated_at = ?
        WHERE op_id = ?
        """,
        (1 if new_enabled else 0, new_seq, json.dumps(merged_params, ensure_ascii=False), now_iso(), op_id),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="更新排产编排算子",
        target_obj=f"{op_id} ({row['name']})",
        before_val=f"enabled={cur_enabled}, seq={cur_seq}, params={json.dumps(cur_params, ensure_ascii=False)}",
        after_val=f"enabled={new_enabled}, seq={new_seq}, params={json.dumps(merged_params, ensure_ascii=False)}",
        approval_status="已生效",
        notes="企业自助配置 APS 编排层算子",
    )
    updated = conn.execute("SELECT * FROM aps_orchestration_operators WHERE op_id = ?", (op_id,)).fetchone()
    assert updated is not None
    d = dict(updated)
    d["is_enabled"] = bool(d["is_enabled"])
    d["is_locked"] = bool(d["is_locked"])
    d["params"] = _safe_json_loads(d.pop("params_json", "{}"), {})
    return d


def save_playbook(
    conn: sqlite3.Connection,
    *,
    name: str,
    description: str = "",
    operator_overrides: dict[str, Any] | None = None,
    actor: str = "计划主管",
) -> dict[str, Any]:
    """将当前算子组合或自定义覆写保存为企业专属排产剧本。"""
    ensure_aps_orchestration_seeded(conn)
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("剧本名称不能为空")

    if operator_overrides is None:
        ops = _list_operators(conn)
        operator_overrides = {
            op["op_id"]: {"enabled": op["is_enabled"], "params": op["params"]}
            for op in ops
            if not op["is_locked"]
        }

    existing_ids = [str(r["playbook_id"]) for r in conn.execute("SELECT playbook_id FROM aps_playbooks").fetchall()]
    nums = [int(m.group(1)) for pid in existing_ids if (m := re.search(r"PB-CUSTOM-(\d+)", pid))]
    new_id = f"PB-CUSTOM-{max(nums, default=0) + 1:03d}"
    ts = now_iso()

    conn.execute(
        """
        INSERT INTO aps_playbooks
        (playbook_id, name, description, is_builtin, operator_overrides_json, created_by, created_at)
        VALUES (?,?,?,0,?,?,?)
        """,
        (
            new_id,
            clean_name,
            description.strip() or f"由 {actor} 保存的企业专属排产编排剧本",
            json.dumps(operator_overrides, ensure_ascii=False),
            actor,
            ts,
        ),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="保存排产剧本",
        target_obj=f"{new_id} ({clean_name})",
        before_val="",
        after_val=json.dumps(operator_overrides, ensure_ascii=False)[:300],
        approval_status="已生效",
        notes="沉淀企业专属排产算子剧本",
    )
    return {
        "playbook_id": new_id,
        "name": clean_name,
        "description": description.strip() or f"由 {actor} 保存的企业专属排产编排剧本",
        "is_builtin": False,
        "operator_overrides": operator_overrides,
        "created_by": actor,
        "created_at": ts,
    }


def _merge_operator_plan(
    base_operators: list[dict[str, Any]],
    overrides: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    plan: dict[str, dict[str, Any]] = {}
    for op in base_operators:
        plan[op["op_id"]] = {
            "op_id": op["op_id"],
            "name": op["name"],
            "stage": op["stage"],
            "is_locked": bool(op["is_locked"]),
            "enabled": bool(op["is_enabled"]),
            "params": copy.deepcopy(op["params"]),
        }
    if not overrides:
        return plan
    for op_id, patch in overrides.items():
        if op_id not in plan or not isinstance(patch, dict):
            continue
        entry = plan[op_id]
        if not entry["is_locked"] and "enabled" in patch:
            entry["enabled"] = bool(patch["enabled"])
        if isinstance(patch.get("params"), dict):
            entry["params"].update(patch["params"])
    return plan


def _resolve_chinese_aliases(conn: sqlite3.Connection | None, text: str) -> tuple[str, list[str]]:
    """把中文产线名/品类名（如'礼盒线'、'糕点线'）和中文商品名映射为内部编码，确保自然语言无需记代码即可命中求解器。"""
    if conn is None or not text:
        return text, []
    normalized = text
    matched_sku_ids: list[str] = []
    line_rows = conn.execute("SELECT line_code, line_name, category FROM production_lines").fetchall()
    for r in line_rows:
        code = str(r["line_code"]).upper()
        lname = str(r["line_name"] or "")
        cat = str(r["category"] or "")
        # 例如 "礼盒包装线" / "礼盒线" -> 替换为 L4，同时保留语义上下文
        aliases = [lname]
        if cat:
            aliases.append(f"{cat}线")
            aliases.append(f"{cat}产线")
        for alias in sorted(set(a for a in aliases if a), key=len, reverse=True):
            if alias in normalized and code not in normalized:
                normalized = normalized.replace(alias, code)
    sku_rows = conn.execute("SELECT sku_id, sku_name FROM skus").fetchall()
    for r in sku_rows:
        sid = str(r["sku_id"]).upper()
        sname = str(r["sku_name"] or "")
        short_name = re.sub(r"\s*\d+(?:g|kg|ml|L)\b", "", sname, flags=re.I).strip()
        if (sname and sname in text) or (len(short_name) >= 2 and short_name in text):
            matched_sku_ids.append(sid)
    return normalized, sorted(set(matched_sku_ids))


def _extract_deterministic_patches(
    text: str,
    current_plan: dict[str, dict[str, Any]],
    *,
    source_label: str,
    conn: sqlite3.Connection | None = None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """确定性解析中文业务规则/意图，输出结构化算子补丁与说明轨迹。"""
    if not text or not text.strip():
        return {}, []
    t, alias_skus = _resolve_chinese_aliases(conn, text.strip())
    patches: dict[str, dict[str, Any]] = {}
    notes: list[str] = []

    def _ensure(op_id: str) -> dict[str, Any]:
        if op_id not in patches:
            patches[op_id] = {"params": {}}
        elif "params" not in patches[op_id]:
            patches[op_id]["params"] = {}
        return patches[op_id]

    # 1. 指定产线禁止加班：如 "L2禁止加班" / "L2、L4 严禁周末加班"
    ban_match = re.findall(r"((?:L\d+[、,，/\s]*)+)(?:线)?(?:禁止|严禁|不|别|取消|关闭)[^，。；;]{0,8}加班", t, re.I)
    if not ban_match:
        ban_match = re.findall(r"(?:禁止|严禁|不|别|取消)[^，。；;]{0,6}((?:L\d+[、,，/\s]*)+)(?:线)?[^，。；;]{0,6}加班", t, re.I)
    banned_lines: list[str] = []
    for seg in ban_match:
        banned_lines.extend([x.upper() for x in re.findall(r"L\d+", seg, re.I)])
    if banned_lines:
        cur_banned = list(current_plan.get("op_overtime_policy", {}).get("params", {}).get("banned_lines") or [])
        merged_ban = sorted(set([x.upper() for x in cur_banned] + banned_lines))
        _ensure("op_overtime_policy")["params"]["banned_lines"] = merged_ban
        notes.append(f"[{source_label}] 产线 {', '.join(sorted(set(banned_lines)))} 加入禁加班黑名单")
    elif re.search(r"(?:零加班|不加班|禁止加班|严禁加班|关闭加班|取消加班)", t):
        p = _ensure("op_overtime_policy")
        p["enabled"] = False
        p["params"]["daily_ot_cap_h"] = 0.0
        p["params"]["allow_weekend_ot"] = False
        p["params"]["weekend_ot_cap_h"] = 0.0
        notes.append(f"[{source_label}] 关闭全局弹性加班，严控加班成本")
    else:
        # 独立解析周末加班开关与周末单日加班上限（企业可配置/知识库文档直出）
        if re.search(r"(?:周末|周日|休息日|节假日)[^，。；;]{0,6}(?:不加班|禁加班|禁止加班|严禁加班|停班)|(?:禁止|严禁|不安排)[^，。；;]{0,6}(?:周末|周日|休息日)加班", t):
            p = _ensure("op_overtime_policy")
            p["params"]["allow_weekend_ot"] = False
            p["params"]["weekend_ot_cap_h"] = 0.0
            notes.append(f"[{source_label}] 禁止周末/休息日加班（allow_weekend_ot=False）")
        else:
            wknd_m = re.search(r"(?:周末|周日|休息日)[^\d，。；;]{0,10}加班[^\d]{0,6}(\d+(?:\.\d+)?)\s*(?:h|小时)", t, re.I)
            if wknd_m:
                wval = max(0.0, min(12.0, float(wknd_m.group(1))))
                p = _ensure("op_overtime_policy")
                p["enabled"] = True
                p["params"]["allow_weekend_ot"] = wval > 0
                p["params"]["weekend_ot_cap_h"] = wval
                notes.append(f"[{source_label}] 周末/休息日单日加班上限设为 {wval:g}h")
        ot_h_m = re.search(r"(?:工作日|每日|班后|平时)?加班[^\d]{0,6}(\d+(?:\.\d+)?)\s*(?:h|小时)", t, re.I)
        if ot_h_m and not re.search(r"(?:周末|周日|休息日)[^\d，。；;]{0,10}加班[^\d]{0,6}" + re.escape(ot_h_m.group(1)), t):
            val = max(0.5, min(6.0, float(ot_h_m.group(1))))
            p = _ensure("op_overtime_policy")
            p["enabled"] = True
            p["params"]["daily_ot_cap_h"] = val
            notes.append(f"[{source_label}] 启用弹性加班，工作日每日上限调至 {val:g}h")

    # 2. 过敏原 / 乳制品 / CIP 深度清洗
    if re.search(r"(?:CIP|cip|深度清洗|过敏原|坚果|花生|乳酸菌|乳制品|清洗隔离)", t):
        p = _ensure("op_allergen_cip")
        p["enabled"] = True
        cip_min_m = re.search(r"(?:CIP|清洗)[^\d]{0,8}(\d+)\s*(?:分钟|min|分)", t, re.I)
        if not cip_min_m:
            cip_min_m = re.search(r"(\d+)\s*(?:分钟|min)[^\n，。；;]{0,8}(?:CIP|清洗)", t, re.I)
        if cip_min_m:
            p["params"]["cip_duration_min"] = max(15, min(180, int(cip_min_m.group(1))))
        if re.search(r"(?:不放最后|按交期插清洗|不尾排|强制插清洗)", t):
            p["params"]["push_to_end"] = False
        elif re.search(r"(?:放最后|排最后|尾排|末尾|放尾段)", t):
            p["params"]["push_to_end"] = True
        if re.search(r"(?:切换.*清洗|双向清洗|强清洗|每次.*CIP)", t):
            p["params"]["cip_on_allergen_switch"] = True
        dur_disp = p["params"].get(
            "cip_duration_min",
            current_plan.get("op_allergen_cip", {}).get("params", {}).get("cip_duration_min", 45),
        )
        mode_disp = "尾排隔离" if p["params"].get("push_to_end", True) else "按交期触发CIP清洗"
        notes.append(f"[{source_label}] 启用过敏原/乳制品 CIP 算子（{mode_disp}，清洗时长 {dur_disp} 分钟）")

    # 3. 预防性设备保养缓冲
    buf_m = re.search(r"(?:缓冲|预留|保养|点检)[^\d]{0,8}(\d+(?:\.\d+)?)\s*(?:h|小时)", t, re.I)
    if not buf_m:
        buf_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:h|小时)[^\n，。；;]{0,8}(?:缓冲|保养|点检)", t, re.I)
    if buf_m:
        bh = max(0.5, min(12.0, float(buf_m.group(1))))
        p = _ensure("op_maintenance_buffer")
        p["enabled"] = True
        p["params"]["buffer_hours_per_line"] = bh
        buf_lines = sorted(set([x.upper() for x in re.findall(r"(L\d+)(?=线?[^\n，。；;]{0,10}(?:缓冲|预留|保养))", t, re.I)]))
        if buf_lines:
            p["params"]["target_lines"] = buf_lines
        notes.append(
            f"[{source_label}] 开启维护缓冲 {bh:g}h（作用产线：{', '.join(buf_lines) if buf_lines else '全厂产线'}）"
        )

    # 4. 指定 SKU / MO 优先提权（支持编码或中文商品名）
    if re.search(r"(?:优先|提权|加急|先排|保供)", t):
        skus = sorted(set([x.upper() for x in re.findall(r"SKU-\d+", t, re.I)] + alias_skus))
        mos = sorted(set([x.upper() for x in re.findall(r"MO-[\w-]+", t, re.I)]))
        if skus or mos:
            p = _ensure("op_profile_priority")
            p["enabled"] = True
            cur_skus = list(current_plan.get("op_profile_priority", {}).get("params", {}).get("boosted_skus") or [])
            cur_mos = list(current_plan.get("op_profile_priority", {}).get("params", {}).get("boosted_mos") or [])
            if skus:
                p["params"]["boosted_skus"] = sorted(set(cur_skus + skus))
            if mos:
                p["params"]["boosted_mos"] = sorted(set(cur_mos + mos))
            notes.append(f"[{source_label}] 启用重点商品提权，优先排产 {', '.join(skus + mos)}")

    # 5. 同族聚类 / 换线优先 vs 交期冲刺
    if re.search(r"(?:同族|同SKU|聚类|少换线|换线优先|减少换线|精益)", t):
        p = _ensure("op_family_cluster")
        p["enabled"] = True
        b = _ensure("op_due_setup_balance")
        b["params"]["setup_weight"] = 0.65
        b["params"]["due_weight"] = 0.25
        notes.append(f"[{source_label}] 开启同 SKU 聚类降换线，调高换线权重至 0.65")
    elif re.search(r"(?:交期优先|保交期|冲刺交付|抢交付)", t):
        p = _ensure("op_family_cluster")
        p["enabled"] = False
        b = _ensure("op_due_setup_balance")
        b["params"]["due_weight"] = 0.75
        b["params"]["setup_weight"] = 0.15
        notes.append(f"[{source_label}] 切换交期冲刺权重（交期 0.75 / 换线 0.15）")

    # 6. 跨线自动分流 / 动态到料解锁 / 局部寻优
    if re.search(r"(?:跨线|备选产线|备线|分流)", t):
        p = _ensure("op_alt_line_routing")
        p["enabled"] = True
        notes.append(f"[{source_label}] 开启主/备产线跨线自动分流（消除瓶颈线溢出）")
    if re.search(r"(?:ATP|CTP|在途解锁|到料解锁|到货时间窗|动态齐套)", t, re.I):
        p = _ensure("op_dynamic_atp_window")
        p["enabled"] = True
        notes.append(f"[{source_label}] 启用在途物料 ETA 动态齐套时间窗（到料后自动解锁排产）")
    if re.search(r"(?:寻优|数学优化|局部搜索|最优排程)", t):
        p = _ensure("op_local_search_opt")
        p["enabled"] = True
        notes.append(f"[{source_label}] 启用两阶段局部邻域数学寻优")

    return patches, notes


def _apply_patches_inplace(
    plan: dict[str, dict[str, Any]],
    patches: dict[str, dict[str, Any]],
) -> None:
    for op_id, patch in patches.items():
        if op_id not in plan or not isinstance(patch, dict):
            continue
        entry = plan[op_id]
        if not entry["is_locked"] and "enabled" in patch:
            entry["enabled"] = bool(patch["enabled"])
        if isinstance(patch.get("params"), dict):
            entry["params"].update(patch["params"])


def _compute_shadow_diff(baseline: dict[str, Any], draft: dict[str, Any]) -> dict[str, Any]:
    """计算 AI 编排草案相对于当前生效排产基线的影子对比 KPI 与工单排程变化。"""
    base_map = {str(x["mo_id"]): x for x in baseline.get("items", [])}
    seq_changes: list[dict[str, Any]] = []
    for item in draft.get("items", []):
        mo_id = str(item["mo_id"])
        prev = base_map.get(mo_id)
        if not prev:
            continue
        b_win = f"{prev['start_date']}~{prev['end_date']}" if prev.get("start_date") else str(prev.get("status"))
        a_win = f"{item['start_date']}~{item['end_date']}" if item.get("start_date") else str(item.get("status"))
        b_slot = prev.get("start_slot")
        a_slot = item.get("start_slot")
        changed = (
            b_win != a_win
            or prev.get("status") != item.get("status")
            or prev.get("setup_type") != item.get("setup_type")
            or (b_slot is not None and a_slot is not None and abs(float(b_slot) - float(a_slot)) >= 0.08)
        )
        if changed:
            reasons: list[str] = []
            if item.get("setup_type") == "CIP深度清洗":
                reasons.append(f"插入 CIP 清洗 {item['setup_hours']}h")
            if item.get("rerouted_from"):
                reasons.append(f"跨线分流 {item['rerouted_from']}→{item['line_code']}")
            if item.get("atp_unlocked"):
                reasons.append(f"在途到料解锁（ETA {item.get('material_eta_date', '')}）")
            if item.get("is_allergen"):
                reasons.append("过敏原/乳制品隔离重序")
            if item.get("profile_boosted"):
                reasons.append("低周转/指定提权")
            if prev.get("used_overtime") != item.get("used_overtime"):
                reasons.append("关闭加班" if not item.get("used_overtime") else "启用加班")
            if not reasons:
                reasons.append("算子重序/缓冲顺延")
            seq_changes.append(
                {
                    "mo_id": mo_id,
                    "sku_id": item["sku_id"],
                    "sku_name": item["sku_name"],
                    "line_code": item["line_code"],
                    "before_window": b_win,
                    "after_window": a_win,
                    "before_status": prev["status"],
                    "after_status": item["status"],
                    "change_reason": "；".join(reasons),
                }
            )

    return {
        "baseline_plan_id": baseline.get("plan_id", "方案C"),
        "otd_pct_before": baseline.get("otd_pct", 0.0),
        "otd_pct_after": draft.get("otd_pct", 0.0),
        "otd_delta": round(float(draft.get("otd_pct", 0.0)) - float(baseline.get("otd_pct", 0.0)), 1),
        "setup_hours_before": baseline.get("setup_hours", 0.0),
        "setup_hours_after": draft.get("setup_hours", 0.0),
        "setup_delta": round(float(draft.get("setup_hours", 0.0)) - float(baseline.get("setup_hours", 0.0)), 2),
        "cip_hours_after": draft.get("cip_hours", 0.0),
        "overtime_cost_before": baseline.get("overtime_cost", 0.0),
        "overtime_cost_after": draft.get("overtime_cost", 0.0),
        "overtime_cost_delta": round(float(draft.get("overtime_cost", 0.0)) - float(baseline.get("overtime_cost", 0.0)), 0),
        "overflow_before": baseline.get("overflow_jobs", 0),
        "overflow_after": draft.get("overflow_jobs", 0),
        "overflow_delta": int(draft.get("overflow_jobs", 0)) - int(baseline.get("overflow_jobs", 0)),
        "load_pct_before": baseline.get("load_pct", 0.0),
        "load_pct_after": draft.get("load_pct", 0.0),
        "load_delta": round(float(draft.get("load_pct", 0.0)) - float(baseline.get("load_pct", 0.0)), 1),
        "rerouted_jobs": int(draft.get("rerouted_jobs", 0)),
        "atp_unlocked_jobs": int(draft.get("atp_unlocked_jobs", 0)),
        "optimizer_gain": draft.get("optimizer_gain") or {},
        "changed_job_count": len(seq_changes),
        "sequence_changes": seq_changes[:10],
    }


def _next_draft_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT draft_id FROM aps_draft_runs").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"APS-DRAFT-(\d+)", str(r["draft_id"])))]
    return f"APS-DRAFT-{max(nums, default=0) + 1:03d}"


def run_ai_aps_orchestration(
    conn: sqlite3.Connection,
    *,
    playbook_id: str | None = None,
    user_intent: str = "",
    factory: str = "all",
    actor: str = "排程员",
    parent_draft_id: str = "",
    horizon_days: int = 7,
    start_date: str | None = None,
) -> dict[str, Any]:
    """执行一次 AI 有限排产编排：
    读取算子库 + 选中剧本 + 生效知识库规则 + SKU画像风险 + 用户自然语言指令
    -> 编译算子参数补丁 -> 调用确定性有限产能求解器 -> 生成「待人工审核」版本草案与影子对比。
    """
    ensure_aps_orchestration_seeded(conn)
    base_operators = _list_operators(conn)
    playbooks = {p["playbook_id"]: p for p in _list_playbooks(conn)}
    selected_pb = playbooks.get(playbook_id or "") if playbook_id else None

    # 1. 装载算子库 + 剧本覆写
    op_plan = _merge_operator_plan(
        base_operators,
        selected_pb["operator_overrides"] if selected_pb else None,
    )
    trace: list[dict[str, Any]] = [
        {
            "step": 1,
            "stage": "装载编排层配置",
            "summary": (
                f"已加载 {len(base_operators)} 个企业算子"
                + (f"，并套用剧本「{selected_pb['name']}」" if selected_pb else "（按企业当前算子配置执行）")
            ),
            "detail": f"启用算子：{', '.join(v['name'] for v in op_plan.values() if v['enabled'])}",
        }
    ]

    # 2. 检索生效知识库规则，自动编译 KB 规则到算子补丁
    kb_rules = _load_active_aps_kb_rules(conn)
    matched_rules: list[dict[str, Any]] = []
    kb_patch_notes: list[str] = []
    for r in kb_rules:
        rid = str(r["rule_id"])
        rule_text = f"{r['description']} {r['condition']} {r['action']}"
        if rid == "KB-010":
            matched_rules.append({"rule_id": rid, "description": r["description"], "effect": "硬护栏生效：缺料工单自动转入待排队列"})
            continue
        if rid == "KB-014":
            eff = "冻结期工单锁生效，已下发冻结工单锁定原位" if op_plan["op_freeze_lock"]["enabled"] else "当前剧本已临时关闭冻结锁"
            matched_rules.append({"rule_id": rid, "description": r["description"], "effect": eff})
            continue
        patches, notes = _extract_deterministic_patches(rule_text, op_plan, source_label=rid, conn=conn)
        if patches:
            _apply_patches_inplace(op_plan, patches)
            kb_patch_notes.extend(notes)
            matched_rules.append(
                {
                    "rule_id": rid,
                    "description": r["description"],
                    "effect": "；".join(notes),
                }
            )
            conn.execute("UPDATE knowledge_rules SET hit_count = hit_count + 1 WHERE rule_id = ?", (rid,))

    trace.append(
        {
            "step": 2,
            "stage": "检索企业知识库规则",
            "summary": f"命中 {len(matched_rules)} 条生效排产/产能规则",
            "detail": "；".join(kb_patch_notes) if kb_patch_notes else "命中 KB-010 缺料硬闸与 KB-014 冻结期约束",
        }
    )

    # 3. 结合 SKU 画像低库存风险
    low_cov_rows = conn.execute(
        """
        SELECT f.sku_id, s.sku_name, f.coverage_weeks
        FROM finished_goods_inventory f
        JOIN skus s ON s.sku_id = f.sku_id
        WHERE f.coverage_weeks < 1.5
        ORDER BY f.coverage_weeks ASC
        LIMIT 5
        """
    ).fetchall()
    low_cov_desc = (
        "，".join(f"{r['sku_id']}({r['sku_name']} 仅剩{r['coverage_weeks']}周)" for r in low_cov_rows)
        if low_cov_rows
        else "当前无低于 1.5 周的低库存告警 SKU"
    )
    trace.append(
        {
            "step": 3,
            "stage": "扫描 SKU 画像与库存风险",
            "summary": f"识别到 {len(low_cov_rows)} 个低库存风险品",
            "detail": low_cov_desc,
        }
    )

    # 4. 解析用户自然语言指令（确定性规则 + 可选 LLM 增强）
    intent_patches, intent_notes = _extract_deterministic_patches(user_intent, op_plan, source_label="计划员指令", conn=conn)
    _apply_patches_inplace(op_plan, intent_patches)

    ai_mode = "deterministic"
    llm_rationale = ""
    llm_applied_patches = False
    if user_intent.strip() and llm_client.get_effective_llm_config(conn).configured:
        sys_prompt = (
            "你是制造企业有限排产(APS) AI 编排器。请根据用户自然语言排产要求和当前算子配置，"
            "输出 JSON 对象：{\"rationale\": \"一句话解释你的算子编排权衡\", \"patches\": {\"op_id\": {\"enabled\": true/false, \"params\": {...}}}}。"
            "硬规则：绝不允许关闭 op_kitting_gate；只返回可识别的 op_id 补丁，不要编造数字。"
        )
        user_msg = json.dumps(
            {
                "user_intent": user_intent,
                "playbook": selected_pb["name"] if selected_pb else "当前企业配置",
                "current_operators": {k: {"enabled": v["enabled"], "params": v["params"]} for k, v in op_plan.items()},
                "matched_kb_rules": matched_rules,
            },
            ensure_ascii=False,
        )
        llm_res, _llm_tag = llm_client.chat_json(
            conn,
            system_prompt=sys_prompt,
            user_prompt=user_msg,
            temperature=0.1,
        )
        if isinstance(llm_res, dict):
            ai_mode = "llm_orchestrated"
            llm_rationale = str(llm_res.get("rationale") or "")
            raw_patches = llm_res.get("patches")
            if isinstance(raw_patches, dict):
                raw_patches.pop("op_kitting_gate", None)  # 硬护栏兜底
                if raw_patches:
                    _apply_patches_inplace(op_plan, raw_patches)
                    llm_applied_patches = True

    line_map = _line_name_map(conn)
    executable_effects = [
        _humanize_text(n.replace("[计划员指令] ", ""), line_map) for n in intent_notes
    ]
    if llm_applied_patches and llm_rationale:
        executable_effects.append(_humanize_text(llm_rationale, line_map))
    advisory_notes: list[str] = []
    if user_intent.strip() and not executable_effects:
        advisory_notes.append(
            f"「{user_intent.strip()}」暂超出当前排产求解器自动约束范围，已如实记为人工核对提醒，未伪装成自动求解生效。"
        )

    trace.append(
        {
            "step": 4,
            "stage": "AI 编译排产意图与算子参数",
            "summary": (
                f"编排模式：{'大模型 + 确定性护栏' if ai_mode == 'llm_orchestrated' else '确定性规则编排'}"
                + (f"（已应用 {len(intent_notes)} 项意图补丁）" if intent_notes else "")
            ),
            "detail": (llm_rationale + "；" if llm_rationale else "")
            + ("；".join(intent_notes) if intent_notes else "未输入额外指令，按剧本与知识库规则编排"),
        }
    )

    # 5. 调用确定性有限产能求解器计算草案，并与当前生效基线做影子对比
    baseline_overview = aps_service.get_aps_overview(conn, factory=factory)
    baseline_plan = baseline_overview["active_plan"]

    draft_id = _next_draft_id(conn)
    version_no = 1
    if parent_draft_id:
        prow = conn.execute("SELECT version_no FROM aps_draft_runs WHERE draft_id = ?", (parent_draft_id,)).fetchone()
        if prow:
            version_no = int(prow["version_no"]) + 1
    else:
        max_v = conn.execute("SELECT MAX(version_no) AS mv FROM aps_draft_runs").fetchone()
        version_no = int(max_v["mv"] or 0) + 1

    draft_plan_title = f"{draft_id} (v{version_no})"
    result_plan = aps_service.solve_with_operators(
        conn,
        operator_config=op_plan,
        factory=factory,
        plan_id=draft_plan_title,
        strategy=selected_pb["name"] if selected_pb else "AI算子编排",
        horizon_days=horizon_days,
        start_date=start_date,
    )
    shadow_diff = _compute_shadow_diff(baseline_plan, result_plan)
    shadow_diff["compilation"] = {
        "executable_effects": executable_effects,
        "advisory_notes": advisory_notes,
        "intent_fully_compiled": bool(executable_effects) or not bool(user_intent.strip()),
    }

    trace.append(
        {
            "step": 5,
            "stage": "有限产能确定性求解与影子对比",
            "summary": (
                f"求解完成：准时率 {result_plan['otd_pct']}%（较基线 {shadow_diff['otd_delta']:+.1f}%），"
                f"换线 {result_plan['setup_hours']}h（含 CIP 清洗 {result_plan['cip_hours']}h），"
                f"加班费 ¥{result_plan['overtime_cost']:,.0f}"
            ),
            "detail": f"共影响 {shadow_diff['changed_job_count']} 张工单时窗/顺序，状态置为「待人工审核」，等待计划主管签核。",
        }
    )

    ts = now_iso()
    conn.execute(
        """
        INSERT INTO aps_draft_runs
        (draft_id, version_no, parent_draft_id, factory, playbook_id, playbook_name, user_intent,
         status, ai_mode, operator_plan_json, matched_rules_json, trace_json, shadow_diff_json,
         result_plan_json, review_feedback, created_kb_rule_id, reviewed_by, created_at, reviewed_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'','','',?,'')
        """,
        (
            draft_id,
            version_no,
            parent_draft_id,
            factory or "all",
            selected_pb["playbook_id"] if selected_pb else "",
            selected_pb["name"] if selected_pb else "当前企业算子配置",
            user_intent.strip(),
            "待人工审核",
            ai_mode,
            json.dumps(op_plan, ensure_ascii=False),
            json.dumps(matched_rules, ensure_ascii=False),
            json.dumps(trace, ensure_ascii=False),
            json.dumps(shadow_diff, ensure_ascii=False),
            json.dumps(result_plan, ensure_ascii=False),
            ts,
        ),
    )

    append_audit(
        conn,
        actor=actor,
        action_type="AI有限排产编排",
        target_obj=draft_id,
        before_val=f"基线 {baseline_plan['plan_id']} (准时率 {baseline_plan['otd_pct']}%)",
        after_val=f"草案 v{version_no} 待审核 (准时率 {result_plan['otd_pct']}%, CIP {result_plan['cip_hours']}h, 加班费 ¥{result_plan['overtime_cost']:,.0f})",
        approval_status="待人工审核",
        notes=user_intent.strip() or (selected_pb["name"] if selected_pb else "默认算子编排"),
    )

    row = conn.execute("SELECT * FROM aps_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
    assert row is not None
    return _hydrate_draft(row)


def _synthesize_kb_rule_from_feedback(
    conn: sqlite3.Connection,
    feedback_text: str,
) -> dict[str, str]:
    """将计划员自然语言审核意见沉淀为结构化 KB-* 知识库规则（优先 LLM 结构化，确定性兜底）。"""
    rows = conn.execute("SELECT rule_id FROM knowledge_rules").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"KB-(\d+)", str(r["rule_id"])))]
    next_id = f"KB-{max(nums, default=14) + 1:03d}"

    fb = feedback_text.strip()
    rule = {
        "rule_id": next_id,
        "category": "排产",
        "description": fb[:36] + ("…" if len(fb) > 36 else ""),
        "condition": "每周有限产能排产与 AI 编排时触发",
        "action": fb,
    }
    if llm_client.get_effective_llm_config(conn).configured:
        res, _llm_tag = llm_client.chat_json(
            conn,
            system_prompt="请把计划员的排产经验反馈整理为 JSON：{\"category\":\"排产\",\"description\":\"不超过20字规则标题\",\"condition\":\"触发条件\",\"action\":\"可执行排产动作\"}。",
            user_prompt=fb,
            temperature=0.1,
        )
        if isinstance(res, dict) and res.get("description") and res.get("action"):
            rule["category"] = str(res.get("category") or "排产")[:12]
            rule["description"] = str(res["description"])[:40]
            rule["condition"] = str(res.get("condition") or rule["condition"])[:120]
            rule["action"] = str(res["action"])[:200]
    return rule


def review_aps_draft(
    conn: sqlite3.Connection,
    *,
    draft_id: str,
    decision: str,
    feedback_text: str = "",
    save_as_kb_rule: bool = True,
    reorchestrate: bool = False,
    actor: str = "排程主管",
) -> dict[str, Any]:
    """人工审核 AI 排产草案：
    - approve：批准生效，把草案算子配置写回企业编排层，记录审批审计；
    - revise：退回并把计划员经验沉淀为新 KB-* 规则 + 同步补丁到算子库，如 reorchestrate=True 则立刻重排新版草案；
    - reject：驳回草案。
    """
    ensure_aps_orchestration_seeded(conn)
    row = conn.execute("SELECT * FROM aps_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到待审排产草案：{draft_id}")

    draft = _hydrate_draft(row)
    decision_norm = decision.strip().lower()
    if decision_norm not in ("approve", "revise", "reject"):
        raise ValueError("decision 仅支持 approve / revise / reject")

    fb = feedback_text.strip()
    created_rule: dict[str, Any] | None = None
    ts = now_iso()

    if decision_norm == "revise" and not fb:
        raise ValueError("退回并沉淀经验时请填写具体的排产修改建议或工厂经验")

    if fb and (save_as_kb_rule or decision_norm == "revise"):
        synth = _synthesize_kb_rule_from_feedback(conn, fb)
        conn.execute(
            """
            INSERT INTO knowledge_rules
            (rule_id, category, description, condition, action, source, created_at, status, hit_count, notes)
            VALUES (?,?,?,?,?,'排产审核沉淀',?,'生效',1,?)
            """,
            (
                synth["rule_id"],
                synth["category"],
                synth["description"],
                synth["condition"],
                synth["action"],
                ts[:10],
                f"来自 {actor} 对草案 {draft_id} 的审核经验沉淀",
            ),
        )
        created_rule = synth

    if decision_norm == "approve":
        snap_id = snapshot_service.create_snapshot(
            conn,
            domain="aps",
            action_label=f"批准 AI 排产草案 {draft_id}",
            target_ref=draft_id,
            actor=actor,
        )
        # 把批准草案的算子配置同步落盘到企业算子库
        op_plan = draft["operator_plan"]
        for op_id, cfg in op_plan.items():
            if not isinstance(cfg, dict) or cfg.get("is_locked"):
                continue
            conn.execute(
                """
                UPDATE aps_orchestration_operators
                SET is_enabled = ?, params_json = ?, updated_at = ?
                WHERE op_id = ? AND is_locked = 0
                """,
                (
                    1 if cfg.get("enabled") else 0,
                    json.dumps(cfg.get("params") or {}, ensure_ascii=False),
                    ts,
                    op_id,
                ),
            )
        persisted = aps_service.persist_active_aps_schedule(
            conn,
            plan_data=draft["result_plan"],
            source_draft_id=draft_id,
            actor=actor,
        )
        conn.execute(
            """
            UPDATE aps_draft_runs
            SET status = '已批准生效', review_feedback = ?, created_kb_rule_id = ?, reviewed_by = ?, reviewed_at = ?
            WHERE draft_id = ?
            """,
            (fb, created_rule["rule_id"] if created_rule else "", actor, ts, draft_id),
        )
        append_audit(
            conn,
            actor=actor,
            action_type="批准AI排产草案",
            target_obj=draft_id,
            before_val="待人工审核",
            after_val=f"已批准落库唯一生效排程（准时率 {draft['result_plan'].get('otd_pct')}%，快照 {snap_id}）",
            approval_status="已生效",
            notes=fb or "人工确认编排结果并下发全厂生效排程",
        )
        updated_row = conn.execute("SELECT * FROM aps_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
        return {
            "draft": _hydrate_draft(updated_row),
            "created_rule": created_rule,
            "new_draft": None,
            "snapshot_id": snap_id,
            "persisted_schedule": persisted,
        }

    if decision_norm == "reject":
        conn.execute(
            """
            UPDATE aps_draft_runs
            SET status = '已驳回', review_feedback = ?, created_kb_rule_id = ?, reviewed_by = ?, reviewed_at = ?
            WHERE draft_id = ?
            """,
            (fb, created_rule["rule_id"] if created_rule else "", actor, ts, draft_id),
        )
        append_audit(
            conn,
            actor=actor,
            action_type="驳回AI排产草案",
            target_obj=draft_id,
            before_val="待人工审核",
            after_val="已驳回",
            approval_status="已驳回",
            notes=fb or "计划员驳回草案",
        )
        updated_row = conn.execute("SELECT * FROM aps_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
        return {
            "draft": _hydrate_draft(updated_row),
            "created_rule": created_rule,
            "new_draft": None,
        }

    # decision_norm == "revise"
    conn.execute(
        """
        UPDATE aps_draft_runs
        SET status = '已退回重排', review_feedback = ?, created_kb_rule_id = ?, reviewed_by = ?, reviewed_at = ?
        WHERE draft_id = ?
        """,
        (fb, created_rule["rule_id"] if created_rule else "", actor, ts, draft_id),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="排产审核沉淀经验并重排",
        target_obj=draft_id,
        before_val="待人工审核",
        after_val=f"已沉淀规则 {created_rule['rule_id'] if created_rule else '无'}",
        approval_status="已退回重排",
        notes=fb,
    )

    new_draft = None
    if reorchestrate:
        merged_intent = "；".join([x for x in (draft.get("user_intent", ""), fb) if x])
        new_draft = run_ai_aps_orchestration(
            conn,
            playbook_id=draft.get("playbook_id") or None,
            user_intent=merged_intent,
            factory=draft.get("factory") or "all",
            actor=actor,
            parent_draft_id=draft_id,
        )

    updated_row = conn.execute("SELECT * FROM aps_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
    return {
        "draft": _hydrate_draft(updated_row),
        "created_rule": created_rule,
        "new_draft": new_draft,
    }


def _next_kb_rule_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT rule_id FROM knowledge_rules").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"KB-(\d+)", str(r["rule_id"])))]
    return f"KB-{max(nums, default=14) + 1:03d}"


def learn_manual_scheduling_rule(
    conn: sqlite3.Connection,
    *,
    rule_type: str,
    from_line_code: str = "",
    to_line_code: str = "",
    sku_id: str = "",
    sku_name: str = "",
    line_code: str = "",
    buffer_hours: float = 2.0,
    note_text: str = "",
    actor: str = "排程主管",
) -> dict[str, Any]:
    """把老师傅在甘特图上的真实调单动作直接沉淀为求解器可执行的工厂规矩（绝不存空壳文字）。

    支持 5 类动作：
    - reroute_allow: 允许 from_line_code 自动分流到 to_line_code（真写入 op_alt_line_routing）
    - boost_sku: 将指定商品加入重点保供提权名单（真写入 op_profile_priority）
    - ban_line_ot: 将指定产线加入禁止加班名单（真写入 op_overtime_policy）
    - add_line_buffer: 为指定产线开启设备保养安全缓冲（真写入 op_maintenance_buffer）
    - note_only: 诚实记为「人工核对提醒」，不伪装成求解器自动执行
    """
    ensure_aps_orchestration_seeded(conn)
    rt = rule_type.strip().lower()
    line_map = _line_name_map(conn)
    ts = now_iso()
    rule_id = _next_kb_rule_id(conn)
    execution_mode = "auto_enforced"
    plain_title = ""
    action_text = ""

    if rt == "reroute_allow":
        fc = from_line_code.strip().upper()
        tc = to_line_code.strip().upper()
        if not fc or not tc or fc == tc:
            raise ValueError("需要指定不同的来源产线与目标产线")
        op = conn.execute(
            "SELECT params_json FROM aps_orchestration_operators WHERE op_id = 'op_alt_line_routing'"
        ).fetchone()
        params = _safe_json_loads(op["params_json"] if op else "{}", {})
        rmap = dict(params.get("routing_map") or {})
        targets = list(rmap.get(fc) or [])
        if tc not in targets:
            targets.insert(0, tc)
        rmap[fc] = targets
        params["routing_map"] = rmap
        params.setdefault("efficiency_factor", 0.88)
        conn.execute(
            "UPDATE aps_orchestration_operators SET is_enabled = 1, params_json = ?, updated_at = ? WHERE op_id = 'op_alt_line_routing'",
            (json.dumps(params, ensure_ascii=False), ts),
        )
        fn = line_map.get(fc, fc)
        tn = line_map.get(tc, tc)
        plain_title = f"允许{fn}满载时自动分流至{tn}"
        action_text = f"开启跨线分流：{fn}({fc}) 溢出的非冻结工单可自动分流至 {tn}({tc})"
    elif rt == "boost_sku":
        sid = sku_id.strip().upper()
        if not sid:
            raise ValueError("缺少商品标识")
        sname = sku_name.strip()
        if not sname:
            sr = conn.execute("SELECT sku_name FROM skus WHERE sku_id = ?", (sid,)).fetchone()
            sname = str(sr["sku_name"]) if sr else sid
        op = conn.execute(
            "SELECT params_json FROM aps_orchestration_operators WHERE op_id = 'op_profile_priority'"
        ).fetchone()
        params = _safe_json_loads(op["params_json"] if op else "{}", {})
        boosted = list(params.get("boosted_skus") or [])
        if sid not in boosted:
            boosted.append(sid)
        params["boosted_skus"] = boosted
        conn.execute(
            "UPDATE aps_orchestration_operators SET is_enabled = 1, params_json = ?, updated_at = ? WHERE op_id = 'op_profile_priority'",
            (json.dumps(params, ensure_ascii=False), ts),
        )
        plain_title = f"「{sname}」自动优先排产保供"
        action_text = f"重点保供提权：优先保障 {sid}（{sname}）提前排产"
    elif rt == "ban_line_ot":
        lc = line_code.strip().upper()
        if not lc:
            raise ValueError("缺少产线标识")
        op = conn.execute(
            "SELECT params_json FROM aps_orchestration_operators WHERE op_id = 'op_overtime_policy'"
        ).fetchone()
        params = _safe_json_loads(op["params_json"] if op else "{}", {})
        banned = sorted(set([str(x).upper() for x in (params.get("banned_lines") or [])] + [lc]))
        params["banned_lines"] = banned
        conn.execute(
            "UPDATE aps_orchestration_operators SET params_json = ?, updated_at = ? WHERE op_id = 'op_overtime_policy'",
            (json.dumps(params, ensure_ascii=False), ts),
        )
        ln = line_map.get(lc, lc)
        plain_title = f"{ln}不安排加班"
        action_text = f"{lc}禁止加班（不安排班后及周末加班）"
    elif rt == "add_line_buffer":
        lc = line_code.strip().upper()
        bh = max(0.5, min(8.0, float(buffer_hours or 2.0)))
        op = conn.execute(
            "SELECT params_json FROM aps_orchestration_operators WHERE op_id = 'op_maintenance_buffer'"
        ).fetchone()
        params = _safe_json_loads(op["params_json"] if op else "{}", {})
        tlines = sorted(set([str(x).upper() for x in (params.get("target_lines") or [])] + ([lc] if lc else [])))
        params["buffer_hours_per_line"] = bh
        if tlines:
            params["target_lines"] = tlines
        conn.execute(
            "UPDATE aps_orchestration_operators SET is_enabled = 1, params_json = ?, updated_at = ? WHERE op_id = 'op_maintenance_buffer'",
            (json.dumps(params, ensure_ascii=False), ts),
        )
        ln = line_map.get(lc, "全厂产线") if lc else "全厂产线"
        plain_title = f"{ln}每周预留 {bh:g} 小时保养缓冲"
        action_text = f"{lc or '全厂'}每周预留 {bh:g} 小时保养缓冲"
    elif rt == "note_only":
        clean_note = note_text.strip()
        if not clean_note:
            raise ValueError("请填写需要记住的车间经验")
        execution_mode = "advisory_only"
        plain_title = _humanize_text(clean_note[:32] + ("…" if len(clean_note) > 32 else ""), line_map)
        action_text = clean_note
    else:
        raise ValueError(f"不支持的规律类型：{rule_type}")

    conn.execute(
        """
        INSERT INTO knowledge_rules
        (rule_id, category, description, condition, action, source, created_at, status, hit_count, notes)
        VALUES (?,?,?,?,?,'老师傅调单沉淀',?,'生效',1,?)
        """,
        (
            rule_id,
            "排产",
            plain_title,
            "每次排产自动生效" if execution_mode == "auto_enforced" else "人工审核排程时提醒核对",
            action_text,
            ts[:10],
            f"由 {actor} 在排产工作台顺手沉淀（{execution_mode}）",
        ),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="排产顺手沉淀规矩",
        target_obj=f"{rule_id} ({plain_title})",
        before_val="",
        after_val=f"{action_text} [{execution_mode}]",
        approval_status="已生效",
        notes="老师傅调单后顺手沉淀为本厂排产规矩",
    )
    return {
        "rule_id": rule_id,
        "plain_title": plain_title,
        "plain_effect": _humanize_text(action_text, line_map),
        "execution_mode": execution_mode,
        "execution_label": "自动生效" if execution_mode == "auto_enforced" else "人工核对提醒",
    }


def toggle_aps_factory_rule(
    conn: sqlite3.Connection,
    *,
    rule_id: str,
    enabled: bool,
    actor: str = "排程主管",
) -> dict[str, Any]:
    """启停某条本厂排产规矩（安全底线不可停用）。"""
    rid = rule_id.strip().upper()
    if rid in LOCKED_SAFETY_RULE_IDS and not enabled:
        raise ValueError("该条属于车间安全底线规矩，不可停用")
    row = conn.execute("SELECT * FROM knowledge_rules WHERE rule_id = ?", (rid,)).fetchone()
    if row is None:
        raise ValueError(f"未找到排产规矩：{rid}")
    new_status = "生效" if enabled else "停用"
    conn.execute("UPDATE knowledge_rules SET status = ? WHERE rule_id = ?", (new_status, rid))
    append_audit(
        conn,
        actor=actor,
        action_type="切换排产规矩状态",
        target_obj=f"{rid} ({row['description']})",
        before_val=str(row["status"]),
        after_val=new_status,
        approval_status="已生效",
        notes="排产工作台直接切换本厂规矩开关",
    )
    return {"rule_id": rid, "status": new_status, "enabled": enabled}


def get_aps_workbench_diagnostics(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    """为智能排产工作台生成首屏实时诊断建议、3 套可选方案、纯排产本厂规矩列表与最近可撤销快照。"""
    from backend.app.db.cache import cached_read

    return cached_read(
        conn,
        "aps:workbench_diagnostics",
        (str(factory or "all"),),
        lambda: _get_aps_workbench_diagnostics_uncached(conn, factory=factory),
        ttl_sec=120.0,
    )


def _get_aps_workbench_diagnostics_uncached(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    from backend.app.services import decision_options as dec_service

    ensure_aps_orchestration_seeded(conn)
    overview = aps_service.get_aps_overview(conn, factory=factory, include_alternatives=False)
    active = overview["active_plan"]
    line_map = _line_name_map(conn)

    suggestions: list[dict[str, Any]] = []
    busy_lines = [ls for ls in active.get("line_summary", []) if float(ls.get("load_pct", 0)) >= 92.0]
    shortage_jobs = int(active.get("shortage_jobs", 0))
    late_jobs = int(active.get("late_jobs", 0))
    overflow_jobs = int(active.get("overflow_jobs", 0))
    setup_hours = float(active.get("setup_hours", 0.0))

    if busy_lines or overflow_jobs > 0:
        top_line = max(busy_lines, key=lambda x: float(x.get("load_pct", 0))) if busy_lines else None
        if top_line:
            clean_top_name = line_map.get(str(top_line.get("line_code") or ""), _humanize_text(str(top_line.get("line_name") or ""), line_map))
            suggestions.append(
                {
                    "id": "sug_reroute",
                    "severity": "high",
                    "title": f"{clean_top_name}负荷已达 {top_line['load_pct']}%，存在拥堵风险",
                    "action_label": "试算兼容产线分流",
                    "intent_text": f"开启跨线分流，缓解{clean_top_name}拥堵并优先保交期",
                }
            )
    if shortage_jobs > 0:
        suggestions.append(
            {
                "id": "sug_atp",
                "severity": "warn",
                "title": f"{shortage_jobs} 单因物料未齐套被安全拦在待排区",
                "action_label": "试算在途到料预约解锁",
                "intent_text": "启用在途到料动态齐套解锁，到货后自动排产",
                "link_to": "/sop",
                "link_label": "去催料",
            }
        )
    if setup_hours >= 1.0 or late_jobs > 0:
        suggestions.append(
            {
                "id": "sug_cluster",
                "severity": "info",
                "title": (
                    f"当前共 {late_jobs} 单预计延期、换线耗时 {setup_hours}h，可尝试优化排产顺序"
                    if late_jobs > 0
                    else f"当前换线耗时 {setup_hours}h，可通过同款连续排进一步压缩换模"
                ),
                "action_label": "试算同款连续排省换线",
                "intent_text": "开启同款聚类减少换线，并进行局部数学寻优",
            }
        )

    options_payload = dec_service.get_mainline_decision_options(conn, factory=factory)
    factory_rules = _load_active_aps_kb_rules(conn, include_disabled=True)

    # 最近一条可回滚的排产/主线快照，供页面顶部一键撤销
    snap_row = conn.execute(
        """
        SELECT snapshot_id, domain, action_label, created_at
        FROM operation_snapshots
        WHERE status = '可回滚' AND domain IN ('aps', 'plan_bundle')
        ORDER BY created_at DESC, snapshot_id DESC
        LIMIT 1
        """
    ).fetchone()

    return {
        "suggestions": suggestions[:3],
        "decision_options": options_payload.get("options", []),
        "baseline_metrics": options_payload.get("baseline", {}),
        "factory_rules": factory_rules,
        "active_rule_count": sum(1 for r in factory_rules if r.get("status") == "生效"),
        "latest_undo_snapshot": dict(snap_row) if snap_row else None,
        "line_name_map": line_map,
    }
