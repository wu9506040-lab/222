"""需求预测可配置编排层 + AI 预测编排引擎 + 人工审核与知识库经验沉淀闭环。

统一编排层范式（与 APS 编排工作台保持一致）：
1. 7 个可插拔预测算子（数据清洗硬护栏锁定不可关闭、断货还原、外生因子入模、画像路由、Global+Top2集成、P10/P50/P90概率区间、品类-SKU层级一致调和）；
2. 3 套内置预测剧本（旺季大促敏感 / 日常稳健抗噪 / 新品冷启动与间歇）+ 企业自定义剧本保存；
3. AI 读取启用算子 + 剧本 + 生效知识库规则 + 计划员意图 -> 编译算子参数 -> 仿真输出待人工审核草案与影子对比；
4. 人工审核可「批准发布新预测版本」「退回并沉淀经验为 KB 规则并重排新版」或「驳回」。
"""

from __future__ import annotations

import copy
import json
import re
import sqlite3
from typing import Any

from backend.app.core import llm_client
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import forecasting
from backend.app.services import snapshots as snapshot_service

DEFAULT_DEMAND_OPERATORS: list[dict[str, Any]] = [
    {
        "op_id": "dop_cleaning_guard",
        "name": "数据清洗与防泄漏硬闸",
        "stage": "前置硬闸",
        "description": "硬护栏（KB-001~005）：自动去重、过滤负值与全周断货零销量，严格防未来信息泄漏。不可关闭。",
        "is_enabled": 1,
        "is_locked": 1,
        "seq_order": 10,
        "params": {"enforce_dedup": True, "drop_negative": True},
        "kb_binding": "KB-001~005",
    },
    {
        "op_id": "dop_stockout_uncensor",
        "name": "断货需求还原（Uncensoring）",
        "stage": "数据修复",
        "description": "对发生 1~6 天缺货的历史周按缺货天数比例还原真实潜在需求，防止爆品因缺货被模型低估。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 20,
        "params": {"min_stockout_days": 1, "max_restore_ratio": 1.85},
        "kb_binding": "KB-002",
    },
    {
        "op_id": "dop_factor_screen",
        "name": "外生因子相关性/VIF 筛选入模",
        "stage": "特征工程",
        "description": "仅允许通过 |r| 与共线性 VIF 门槛的白名单因子进入多变量 LightGBM 与农历/大促特征集。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 30,
        "params": {"min_corr": 0.30, "max_vif": 5.0},
        "kb_binding": "因子白名单",
    },
    {
        "op_id": "dop_profile_routing",
        "name": "SKU 画像 SBC 四象限模型路由",
        "stage": "模型路由",
        "description": "自动识别平稳、季节/促销、间歇（Croston）与新品冷启动（类比品+Global融合）SKU，路由专属模型族。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 40,
        "params": {"cold_start_weeks": 10},
        "kb_binding": "KB-012/013",
    },
    {
        "op_id": "dop_global_ensemble",
        "name": "跨 SKU 全局模型 + Top-2 集成",
        "stage": "训练集成",
        "description": "训练跨品类共享 Global-LGBM 缓解短序列过拟合，并采用多折滚动回测 + Top-2 误差倒数加权集成。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 50,
        "params": {"cv_folds": 3, "enable_top2_ensemble": True},
        "kb_binding": "多模型集成",
    },
    {
        "op_id": "dop_quantile_risk",
        "name": "概率分位数预测（P10/P50/P90）",
        "stage": "风险区间",
        "description": "基于滚动回测残差分布输出 P10 保守下界、P50 主预测、P90 风险上界，并自动推算动态安全库存。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 60,
        "params": {"z_p90": 1.28},
        "kb_binding": "动态安全库存",
    },
    {
        "op_id": "dop_hierarchy_reconcile",
        "name": "品类-SKU 层级一致性调和",
        "stage": "后处理调和",
        "description": "对品类聚合预测与单品预测执行折中调和（MinT 思路），消除单品噪声漂移并确保汇总口径一致。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 70,
        "params": {"top_down_weight": 0.4},
        "kb_binding": "层级一致",
    },
    {
        "op_id": "dop_price_promo_elasticity",
        "name": "价格折扣弹性与渠道真动销修正",
        "stage": "特征工程",
        "description": "计算对数价格折扣弹性与大促前后憋单/透支系数，并结合渠道库存水位剥离经销商压货假象（Sell-in vs Sell-out）。",
        "is_enabled": 1,
        "is_locked": 0,
        "seq_order": 35,
        "params": {"default_elasticity": -1.35, "post_promo_dip_ratio": 0.08, "max_channel_destock_pct": 0.12},
        "kb_binding": "弹性与真动销",
    },
]

DEFAULT_DEMAND_PLAYBOOKS: list[dict[str, Any]] = [
    {
        "playbook_id": "DPB-PEAK-PROMO",
        "name": "旺季大促高精度剧本（断货还原 + 因子入模）",
        "description": "开启断货需求还原（最高 2.0x）、外生因子直入 MultiVar-LGBM、全局模型 Top-2 集成与 P90 旺季备货上界。",
        "is_builtin": 1,
        "operator_overrides": {
            "dop_stockout_uncensor": {"enabled": True, "params": {"min_stockout_days": 1, "max_restore_ratio": 2.0}},
            "dop_factor_screen": {"enabled": True, "params": {"min_corr": 0.28, "max_vif": 5.0}},
            "dop_profile_routing": {"enabled": True},
            "dop_global_ensemble": {"enabled": True, "params": {"cv_folds": 3, "enable_top2_ensemble": True}},
            "dop_quantile_risk": {"enabled": True, "params": {"z_p90": 1.45}},
            "dop_hierarchy_reconcile": {"enabled": True},
        },
        "created_by": "系统预置",
    },
    {
        "playbook_id": "DPB-STEADY-LEAN",
        "name": "日常稳健抗噪剧本（防过拟合降库存）",
        "description": "收紧因子共线性（VIF≤4.0）、关闭激进断货还原、采用 3 折滚动集成 + 严格品类层级调和，抑制库存虚高。",
        "is_builtin": 1,
        "operator_overrides": {
            "dop_stockout_uncensor": {"enabled": False},
            "dop_factor_screen": {"enabled": True, "params": {"min_corr": 0.35, "max_vif": 4.0}},
            "dop_profile_routing": {"enabled": True},
            "dop_global_ensemble": {"enabled": True, "params": {"cv_folds": 3, "enable_top2_ensemble": True}},
            "dop_quantile_risk": {"enabled": True, "params": {"z_p90": 1.15}},
            "dop_hierarchy_reconcile": {"enabled": True},
        },
        "created_by": "系统预置",
    },
    {
        "playbook_id": "DPB-NEW-SKU",
        "name": "新品冷启动与间歇长尾剧本",
        "description": "强化 SKU 画像四象限路由与 Global-LGBM 跨品借力，为短历史新品与间歇长尾 SKU 生成高鲁棒性区间预测。",
        "is_builtin": 1,
        "operator_overrides": {
            "dop_stockout_uncensor": {"enabled": True, "params": {"min_stockout_days": 1, "max_restore_ratio": 1.6}},
            "dop_factor_screen": {"enabled": True, "params": {"min_corr": 0.30, "max_vif": 5.0}},
            "dop_profile_routing": {"enabled": True, "params": {"cold_start_weeks": 12}},
            "dop_global_ensemble": {"enabled": True, "params": {"cv_folds": 2, "enable_top2_ensemble": True}},
            "dop_quantile_risk": {"enabled": True, "params": {"z_p90": 1.35}},
            "dop_hierarchy_reconcile": {"enabled": False},
        },
        "created_by": "系统预置",
    },
]


def _safe_json(raw: str | None, default: Any) -> Any:
    if not raw:
        return copy.deepcopy(default)
    try:
        return json.loads(raw)
    except Exception:
        return copy.deepcopy(default)


def ensure_demand_orchestration_seeded(conn: sqlite3.Connection) -> None:
    ts = now_iso()
    for op in DEFAULT_DEMAND_OPERATORS:
        if not conn.execute("SELECT 1 FROM demand_orchestration_operators WHERE op_id = ?", (op["op_id"],)).fetchone():
            conn.execute(
                """
                INSERT INTO demand_orchestration_operators
                (op_id, name, stage, description, is_enabled, is_locked, seq_order, params_json, kb_binding, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    op["op_id"], op["name"], op["stage"], op["description"],
                    int(op["is_enabled"]), int(op["is_locked"]), int(op["seq_order"]),
                    json.dumps(op["params"], ensure_ascii=False), op["kb_binding"], ts,
                ),
            )
    for pb in DEFAULT_DEMAND_PLAYBOOKS:
        if not conn.execute("SELECT 1 FROM demand_playbooks WHERE playbook_id = ?", (pb["playbook_id"],)).fetchone():
            conn.execute(
                """
                INSERT INTO demand_playbooks
                (playbook_id, name, description, is_builtin, operator_overrides_json, created_by, created_at)
                VALUES (?,?,?,?,?,?,?)
                """,
                (
                    pb["playbook_id"], pb["name"], pb["description"], int(pb["is_builtin"]),
                    json.dumps(pb["operator_overrides"], ensure_ascii=False), pb["created_by"], ts,
                ),
            )


def _list_operators(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM demand_orchestration_operators ORDER BY seq_order ASC, op_id ASC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["is_enabled"] = bool(d["is_enabled"])
        d["is_locked"] = bool(d["is_locked"])
        d["params"] = _safe_json(d.pop("params_json", "{}"), {})
        out.append(d)
    return out


def _list_playbooks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM demand_playbooks ORDER BY is_builtin DESC, created_at DESC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["is_builtin"] = bool(d["is_builtin"])
        d["operator_overrides"] = _safe_json(d.pop("operator_overrides_json", "{}"), {})
        out.append(d)
    return out


def _hydrate_draft(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    d["operator_plan"] = _safe_json(d.pop("operator_plan_json", "{}"), {})
    d["matched_rules"] = _safe_json(d.pop("matched_rules_json", "[]"), [])
    d["trace"] = _safe_json(d.pop("trace_json", "[]"), [])
    d["shadow_diff"] = _safe_json(d.pop("shadow_diff_json", "{}"), {})
    d["result_summary"] = _safe_json(d.pop("result_summary_json", "{}"), {})
    return d


def _load_active_demand_kb_rules(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM knowledge_rules WHERE status = '生效' ORDER BY rule_id ASC").fetchall()
    kws = ("预测", "模型", "断货", "还原", "冷启动", "间歇", "因子", "VIF", "集成", "层级", "分位数", "安全库存", "促销", "基线")
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        hay = f"{d.get('category', '')} {d.get('description', '')} {d.get('condition', '')} {d.get('action', '')}"
        if d.get("category") in ("模型", "数据质量", "需求事件", "预测") or any(k in hay for k in kws):
            out.append(d)
    return out


def get_demand_studio(conn: sqlite3.Connection, *, factory: str = "all") -> dict[str, Any]:
    ensure_demand_orchestration_seeded(conn)
    draft_rows = conn.execute(
        """
        SELECT * FROM demand_draft_runs
        WHERE (? = 'all' OR factory = ? OR factory = 'all')
        ORDER BY created_at DESC, version_no DESC
        LIMIT 10
        """,
        (factory or "all", factory or "all"),
    ).fetchall()
    return {
        "operators": _list_operators(conn),
        "playbooks": _list_playbooks(conn),
        "drafts": [_hydrate_draft(r) for r in draft_rows],
        "active_demand_kb_rules": _load_active_demand_kb_rules(conn),
        "fva_attribution": forecasting.compute_fva_attribution(conn, factory=factory),
    }


def update_demand_operator(
    conn: sqlite3.Connection,
    *,
    op_id: str,
    is_enabled: bool | None = None,
    seq_order: int | None = None,
    params: dict[str, Any] | None = None,
    actor: str = "计划主管",
) -> dict[str, Any]:
    ensure_demand_orchestration_seeded(conn)
    row = conn.execute("SELECT * FROM demand_orchestration_operators WHERE op_id = ?", (op_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到预测编排算子：{op_id}")
    if bool(row["is_locked"]) and is_enabled is False:
        raise ValueError(f"算子「{row['name']}」为预测安全硬护栏（{row['kb_binding']}），禁止关闭")
    cur_params = _safe_json(row["params_json"], {})
    merged = copy.deepcopy(cur_params)
    if isinstance(params, dict):
        merged.update(params)
    new_en = bool(row["is_enabled"]) if is_enabled is None else bool(is_enabled)
    new_seq = int(row["seq_order"]) if seq_order is None else int(seq_order)
    conn.execute(
        "UPDATE demand_orchestration_operators SET is_enabled=?, seq_order=?, params_json=?, updated_at=? WHERE op_id=?",
        (1 if new_en else 0, new_seq, json.dumps(merged, ensure_ascii=False), now_iso(), op_id),
    )
    append_audit(
        conn, actor=actor, action_type="更新预测编排算子", target_obj=f"{op_id} ({row['name']})",
        before_val=f"enabled={bool(row['is_enabled'])}", after_val=f"enabled={new_en}, params={json.dumps(merged, ensure_ascii=False)}",
        approval_status="已生效", notes="企业自助配置需求预测编排算子",
    )
    upd = conn.execute("SELECT * FROM demand_orchestration_operators WHERE op_id = ?", (op_id,)).fetchone()
    assert upd is not None
    d = dict(upd)
    d["is_enabled"] = bool(d["is_enabled"])
    d["is_locked"] = bool(d["is_locked"])
    d["params"] = _safe_json(d.pop("params_json", "{}"), {})
    return d


def save_demand_playbook(
    conn: sqlite3.Connection,
    *,
    name: str,
    description: str = "",
    operator_overrides: dict[str, Any] | None = None,
    actor: str = "计划主管",
) -> dict[str, Any]:
    ensure_demand_orchestration_seeded(conn)
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("剧本名称不能为空")
    if operator_overrides is None:
        operator_overrides = {
            op["op_id"]: {"enabled": op["is_enabled"], "params": op["params"]}
            for op in _list_operators(conn)
            if not op["is_locked"]
        }
    ids = [str(r["playbook_id"]) for r in conn.execute("SELECT playbook_id FROM demand_playbooks").fetchall()]
    nums = [int(m.group(1)) for pid in ids if (m := re.search(r"DPB-CUSTOM-(\d+)", pid))]
    new_id = f"DPB-CUSTOM-{max(nums, default=0) + 1:03d}"
    ts = now_iso()
    conn.execute(
        """
        INSERT INTO demand_playbooks
        (playbook_id, name, description, is_builtin, operator_overrides_json, created_by, created_at)
        VALUES (?,?,?,0,?,?,?)
        """,
        (new_id, clean_name, description.strip() or f"由 {actor} 保存的企业预测编排剧本", json.dumps(operator_overrides, ensure_ascii=False), actor, ts),
    )
    append_audit(
        conn, actor=actor, action_type="保存预测剧本", target_obj=f"{new_id} ({clean_name})",
        before_val="", after_val=json.dumps(operator_overrides, ensure_ascii=False)[:260],
        approval_status="已生效", notes="沉淀企业专属预测剧本",
    )
    return {
        "playbook_id": new_id,
        "name": clean_name,
        "description": description.strip() or f"由 {actor} 保存的企业预测编排剧本",
        "is_builtin": False,
        "operator_overrides": operator_overrides,
        "created_by": actor,
        "created_at": ts,
    }


def _extract_demand_patches(text: str, *, source_label: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
    if not text or not text.strip():
        return {}, []
    t = text.strip()
    patches: dict[str, dict[str, Any]] = {}
    notes: list[str] = []

    def _ens(op_id: str) -> dict[str, Any]:
        patches.setdefault(op_id, {"params": {}})
        patches[op_id].setdefault("params", {})
        return patches[op_id]

    if re.search(r"(?:关闭|取消|不|禁)[^，。；;]{0,6}(?:断货还原|还原)", t):
        _ens("dop_stockout_uncensor")["enabled"] = False
        notes.append(f"[{source_label}] 关闭断货需求还原，按原始实绩稳健建模")
    elif re.search(r"(?:断货还原|缺货还原|uncensor|还原断货)", t, re.I):
        p = _ens("dop_stockout_uncensor")
        p["enabled"] = True
        rm = re.search(r"(\d+(?:\.\d+)?)\s*(?:倍|x)", t, re.I)
        if rm:
            p["params"]["max_restore_ratio"] = max(1.1, min(2.5, float(rm.group(1))))
        notes.append(f"[{source_label}] 开启断货需求还原（上限 {p['params'].get('max_restore_ratio', 1.85)}x）")

    if re.search(r"(?:关闭|不做|取消)[^，。；;]{0,6}(?:层级|调和)", t):
        _ens("dop_hierarchy_reconcile")["enabled"] = False
        notes.append(f"[{source_label}] 关闭品类-SKU 层级一致性调和")
    elif re.search(r"(?:层级调和|层级一致|品类对齐|总量一致)", t):
        _ens("dop_hierarchy_reconcile")["enabled"] = True
        notes.append(f"[{source_label}] 启用品类-SKU 层级一致性调和")

    if re.search(r"(?:关闭|不用)[^，。；;]{0,6}(?:集成|全局)", t):
        p = _ens("dop_global_ensemble")
        p["params"]["enable_top2_ensemble"] = False
        notes.append(f"[{source_label}] 关闭 Top-2 模型集成，保留单模型择优")
    elif re.search(r"(?:全局模型|集成|ensemble|多折|滚动回测)", t, re.I):
        p = _ens("dop_global_ensemble")
        p["enabled"] = True
        p["params"]["enable_top2_ensemble"] = True
        fm = re.search(r"(\d+)\s*折", t)
        if fm:
            p["params"]["cv_folds"] = max(2, min(4, int(fm.group(1))))
        notes.append(f"[{source_label}] 启用 Global-LGBM + Top-2 集成（{p['params'].get('cv_folds', 3)} 折滚动回测）")

    vif_m = re.search(r"VIF[^\d]{0,4}(\d+(?:\.\d+)?)", t, re.I)
    if vif_m:
        v = max(2.0, min(10.0, float(vif_m.group(1))))
        p = _ens("dop_factor_screen")
        p["enabled"] = True
        p["params"]["max_vif"] = v
        notes.append(f"[{source_label}] 外生因子共线性门槛调整为 VIF ≤ {v:g}")

    if re.search(r"(?:P90|分位数|保守|激进备货|安全库存)", t, re.I):
        p = _ens("dop_quantile_risk")
        p["enabled"] = True
        if "保守" in t or "降库存" in t:
            p["params"]["z_p90"] = 1.05
            notes.append(f"[{source_label}] 收窄 P90 风险系数至 1.05（降库存导向）")
        elif "激进" in t or "大促" in t or "旺季" in t:
            p["params"]["z_p90"] = 1.5
            notes.append(f"[{source_label}] 拉宽 P90 旺季安全缓冲系数至 1.50（防断货导向）")

    return patches, notes


def _next_demand_draft_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT draft_id FROM demand_draft_runs").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"DEM-DRAFT-(\d+)", str(r["draft_id"])))]
    return f"DEM-DRAFT-{max(nums, default=0) + 1:03d}"


def run_ai_demand_orchestration(
    conn: sqlite3.Connection,
    *,
    playbook_id: str | None = None,
    user_intent: str = "",
    factory: str = "all",
    actor: str = "计划员",
    parent_draft_id: str = "",
) -> dict[str, Any]:
    """执行 AI 需求预测编排：算子库 + 剧本 + 知识库 + 自然语言意图 -> 高精度仿真 -> 生成待审草案与影子对比。"""
    ensure_demand_orchestration_seeded(conn)
    base_ops = _list_operators(conn)
    pbs = {p["playbook_id"]: p for p in _list_playbooks(conn)}
    sel_pb = pbs.get(playbook_id or "") if playbook_id else None

    op_plan: dict[str, dict[str, Any]] = {
        op["op_id"]: {
            "op_id": op["op_id"],
            "name": op["name"],
            "stage": op["stage"],
            "is_locked": bool(op["is_locked"]),
            "enabled": bool(op["is_enabled"]),
            "params": copy.deepcopy(op["params"]),
        }
        for op in base_ops
    }
    if sel_pb:
        for oid, patch in (sel_pb.get("operator_overrides") or {}).items():
            if oid in op_plan and isinstance(patch, dict):
                if not op_plan[oid]["is_locked"] and "enabled" in patch:
                    op_plan[oid]["enabled"] = bool(patch["enabled"])
                if isinstance(patch.get("params"), dict):
                    op_plan[oid]["params"].update(patch["params"])

    trace: list[dict[str, Any]] = [
        {
            "step": 1,
            "stage": "装载预测编排层配置",
            "summary": f"已加载 {len(base_ops)} 个预测算子" + (f"，套用剧本「{sel_pb['name']}」" if sel_pb else ""),
            "detail": f"启用算子：{', '.join(v['name'] for v in op_plan.values() if v['enabled'])}",
        }
    ]

    kb_rules = _load_active_demand_kb_rules(conn)
    matched_rules: list[dict[str, Any]] = []
    kb_notes: list[str] = []
    for r in kb_rules:
        rid = str(r["rule_id"])
        txt = f"{r['description']} {r['condition']} {r['action']}"
        if rid in ("KB-001", "KB-002", "KB-012", "KB-013"):
            matched_rules.append({"rule_id": rid, "description": r["description"], "effect": f"内置预测/清洗规则生效：{r['action'][:48]}"})
            continue
        p, n = _extract_demand_patches(txt, source_label=rid)
        if p:
            for oid, patch in p.items():
                if oid in op_plan:
                    if not op_plan[oid]["is_locked"] and "enabled" in patch:
                        op_plan[oid]["enabled"] = bool(patch["enabled"])
                    if isinstance(patch.get("params"), dict):
                        op_plan[oid]["params"].update(patch["params"])
            kb_notes.extend(n)
            matched_rules.append({"rule_id": rid, "description": r["description"], "effect": "；".join(n)})
            conn.execute("UPDATE knowledge_rules SET hit_count = hit_count + 1 WHERE rule_id = ?", (rid,))

    trace.append(
        {
            "step": 2,
            "stage": "检索预测与清洗知识库",
            "summary": f"命中 {len(matched_rules)} 条生效预测/数据规则",
            "detail": "；".join(kb_notes) if kb_notes else "严格遵循 KB-001~005 清洗防泄漏与 KB-012/013 冷启动/间歇路由",
        }
    )

    intent_p, intent_notes = _extract_demand_patches(user_intent, source_label="计划员意图")
    for oid, patch in intent_p.items():
        if oid in op_plan:
            if not op_plan[oid]["is_locked"] and "enabled" in patch:
                op_plan[oid]["enabled"] = bool(patch["enabled"])
            if isinstance(patch.get("params"), dict):
                op_plan[oid]["params"].update(patch["params"])

    ai_mode = "deterministic"
    llm_rationale = ""
    if user_intent.strip() and llm_client.get_effective_llm_config(conn).configured:
        llm_res, _ = llm_client.chat_json(
            conn,
            system_prompt=(
                "你是制造企业需求预测 AI 编排器。请根据用户预测要求和算子配置输出 JSON："
                "{\"rationale\":\"一句话说明算子权衡\",\"patches\":{\"op_id\":{\"enabled\":true/false,\"params\":{}}}}。"
                "硬规则：绝不允许关闭 dop_cleaning_guard。"
            ),
            user_prompt=json.dumps({"user_intent": user_intent, "operators": op_plan}, ensure_ascii=False),
            temperature=0.1,
        )
        if isinstance(llm_res, dict):
            ai_mode = "llm_orchestrated"
            llm_rationale = str(llm_res.get("rationale") or "")
            raw_p = llm_res.get("patches")
            if isinstance(raw_p, dict):
                raw_p.pop("dop_cleaning_guard", None)
                for oid, patch in raw_p.items():
                    if oid in op_plan and isinstance(patch, dict):
                        if not op_plan[oid]["is_locked"] and "enabled" in patch:
                            op_plan[oid]["enabled"] = bool(patch["enabled"])
                        if isinstance(patch.get("params"), dict):
                            op_plan[oid]["params"].update(patch["params"])

    trace.append(
        {
            "step": 3,
            "stage": "AI 编译预测意图与算子参数",
            "summary": f"编排模式：{'大模型 + 确定性护栏' if ai_mode == 'llm_orchestrated' else '确定性规则编排'}",
            "detail": (llm_rationale + "；" if llm_rationale else "")
            + ("；".join(intent_notes) if intent_notes else "按剧本与生效知识库执行标准高精度预测"),
        }
    )

    # 执行高精度预测仿真并与当前生效版本做影子对比
    cur_ov = forecasting.get_demand_overview(conn, factory=factory)
    cur_kpis = cur_ov["kpis"]
    base_ver = cur_ov["version"]
    base_wape = float(cur_kpis.get("baseline_wape") or 13.5)
    base_12w = float(cur_kpis.get("forecast_12w_total") or cur_kpis.get("baseline_12w") or 0.0)

    sim = forecasting.simulate_demand_with_operators(conn, operator_config=op_plan, factory=factory)

    shadow_diff = {
        "baseline_version": base_ver,
        "wape_before": base_wape,
        "wape_after": sim["avg_wape"],
        "wape_delta": round(sim["avg_wape"] - base_wape, 1),
        "bias_after": sim["avg_bias"],
        "total_12w_before": round(base_12w, 1),
        "total_12w_after": sim["total_12w_p50"],
        "total_12w_delta": round(sim["total_12w_p50"] - base_12w, 1),
        "total_12w_p10": sim["total_12w_p10"],
        "total_12w_p90": sim["total_12w_p90"],
        "uncensored_weeks": sim["uncensored_weeks"],
        "restored_qty_total": sim["restored_qty_total"],
        "reconciled_categories": sim["reconciled_categories"],
    }

    trace.append(
        {
            "step": 4,
            "stage": "多模型滚动回测与分位数仿真",
            "summary": f"核心 WAPE {sim['avg_wape']}%（较线上 {base_ver} {shadow_diff['wape_delta']:+.1f}%），断货还原 {sim['uncensored_weeks']} 周（+{sim['restored_qty_total']:,.0f} 箱）",
            "detail": f"P50 12周总量 {sim['total_12w_p50']:,.0f} 箱（P10~P90 区间 {sim['total_12w_p10']:,.0f} ~ {sim['total_12w_p90']:,.0f}），层级调和 {sim['reconciled_categories']} 个品类",
        }
    )
    trace.append(
        {
            "step": 5,
            "stage": "生成待审预测草案与影子对比",
            "summary": "草案已入库（状态：待人工审核），未覆盖线上已发布基线",
            "detail": "经计划主管批准后将发布为新预测版本并自动刷新全量 SKU 画像档案。",
        }
    )

    draft_id = _next_demand_draft_id(conn)
    if parent_draft_id:
        pr = conn.execute("SELECT version_no FROM demand_draft_runs WHERE draft_id = ?", (parent_draft_id,)).fetchone()
        version_no = int(pr["version_no"]) + 1 if pr else 1
    else:
        mv = conn.execute("SELECT MAX(version_no) AS mv FROM demand_draft_runs").fetchone()
        version_no = int(mv["mv"] or 0) + 1

    ts = now_iso()
    conn.execute(
        """
        INSERT INTO demand_draft_runs
        (draft_id, version_no, parent_draft_id, factory, playbook_id, playbook_name, user_intent,
         status, ai_mode, operator_plan_json, matched_rules_json, trace_json, shadow_diff_json,
         result_summary_json, published_version, review_feedback, created_kb_rule_id, reviewed_by, created_at, reviewed_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'','','','',?,'')
        """,
        (
            draft_id, version_no, parent_draft_id, factory or "all",
            sel_pb["playbook_id"] if sel_pb else "", sel_pb["name"] if sel_pb else "当前企业预测算子",
            user_intent.strip(), "待人工审核", ai_mode,
            json.dumps(op_plan, ensure_ascii=False),
            json.dumps(matched_rules, ensure_ascii=False),
            json.dumps(trace, ensure_ascii=False),
            json.dumps(shadow_diff, ensure_ascii=False),
            json.dumps(sim, ensure_ascii=False),
            ts,
        ),
    )
    append_audit(
        conn, actor=actor, action_type="AI需求预测编排", target_obj=draft_id,
        before_val=f"线上 {base_ver} (WAPE {base_wape}%)",
        after_val=f"草案 v{version_no} 待审核 (WAPE {sim['avg_wape']}%, P50 {sim['total_12w_p50']:,.0f}箱)",
        approval_status="待人工审核", notes=user_intent.strip() or (sel_pb["name"] if sel_pb else "默认算子"),
    )
    row = conn.execute("SELECT * FROM demand_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
    assert row is not None
    return _hydrate_draft(row)


def review_demand_draft(
    conn: sqlite3.Connection,
    *,
    draft_id: str,
    decision: str,
    feedback_text: str = "",
    save_as_kb_rule: bool = True,
    reorchestrate: bool = False,
    actor: str = "计划主管",
) -> dict[str, Any]:
    ensure_demand_orchestration_seeded(conn)
    row = conn.execute("SELECT * FROM demand_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到待审预测草案：{draft_id}")
    draft = _hydrate_draft(row)
    dec = decision.strip().lower()
    if dec not in ("approve", "revise", "reject"):
        raise ValueError("decision 仅支持 approve / revise / reject")

    fb = feedback_text.strip()
    if dec == "revise" and not fb:
        raise ValueError("退回并沉淀经验时请填写具体的预测调整经验或规则说明")

    ts = now_iso()
    created_rule: dict[str, Any] | None = None
    if fb and (save_as_kb_rule or dec == "revise"):
        rows = conn.execute("SELECT rule_id FROM knowledge_rules").fetchall()
        nums = [int(m.group(1)) for r in rows if (m := re.search(r"KB-(\d+)", str(r["rule_id"])))]
        next_id = f"KB-{max(nums, default=14) + 1:03d}"
        created_rule = {
            "rule_id": next_id,
            "category": "模型",
            "description": fb[:36] + ("…" if len(fb) > 36 else ""),
            "condition": "每周需求预测 AI 编排与模型回测时触发",
            "action": fb,
        }
        conn.execute(
            """
            INSERT INTO knowledge_rules
            (rule_id, category, description, condition, action, source, created_at, status, hit_count, notes)
            VALUES (?,?,?,?,?,'预测审核沉淀',?,'生效',1,?)
            """,
            (
                created_rule["rule_id"], created_rule["category"], created_rule["description"],
                created_rule["condition"], created_rule["action"], ts[:10],
                f"来自 {actor} 对预测草案 {draft_id} 的审核经验沉淀",
            ),
        )

    if dec == "approve":
        snap_id = snapshot_service.create_snapshot(
            conn,
            domain="demand",
            action_label=f"发布 AI 预测草案 {draft_id}",
            target_ref=draft_id,
            actor=actor,
        )
        # 同步批准的算子配置到企业算子库，并正式发布为新预测版本
        for oid, cfg in draft["operator_plan"].items():
            if not isinstance(cfg, dict) or cfg.get("is_locked"):
                continue
            conn.execute(
                "UPDATE demand_orchestration_operators SET is_enabled=?, params_json=?, updated_at=? WHERE op_id=? AND is_locked=0",
                (1 if cfg.get("enabled") else 0, json.dumps(cfg.get("params") or {}, ensure_ascii=False), ts, oid),
            )
        pub = forecasting.publish_demand_draft_to_version(
            conn,
            draft_result=draft["result_summary"],
            trigger_by=f"AI编排批准({draft_id})",
            actor=actor,
        )
        conn.execute(
            """
            UPDATE demand_draft_runs
            SET status='已批准发布', published_version=?, review_feedback=?, created_kb_rule_id=?, reviewed_by=?, reviewed_at=?
            WHERE draft_id=?
            """,
            (pub["version"], fb, created_rule["rule_id"] if created_rule else "", actor, ts, draft_id),
        )
        append_audit(
            conn, actor=actor, action_type="批准AI预测草案发布", target_obj=f"{draft_id} → {pub['version']}",
            before_val="待人工审核", after_val=f"已发布版本 {pub['version']} (WAPE {pub['baseline_wape']}%，快照 {snap_id})",
            approval_status="已生效", notes=fb or "人工审核通过并发布新预测版本",
        )
        upd = conn.execute("SELECT * FROM demand_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
        return {
            "draft": _hydrate_draft(upd),
            "created_rule": created_rule,
            "published": pub,
            "new_draft": None,
            "snapshot_id": snap_id,
        }

    if dec == "reject":
        conn.execute(
            "UPDATE demand_draft_runs SET status='已驳回', review_feedback=?, created_kb_rule_id=?, reviewed_by=?, reviewed_at=? WHERE draft_id=?",
            (fb, created_rule["rule_id"] if created_rule else "", actor, ts, draft_id),
        )
        append_audit(
            conn, actor=actor, action_type="驳回AI预测草案", target_obj=draft_id,
            before_val="待人工审核", after_val="已驳回", approval_status="已驳回", notes=fb or "驳回草案",
        )
        upd = conn.execute("SELECT * FROM demand_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
        return {"draft": _hydrate_draft(upd), "created_rule": created_rule, "published": None, "new_draft": None}

    conn.execute(
        "UPDATE demand_draft_runs SET status='已退回重算', review_feedback=?, created_kb_rule_id=?, reviewed_by=?, reviewed_at=? WHERE draft_id=?",
        (fb, created_rule["rule_id"] if created_rule else "", actor, ts, draft_id),
    )
    append_audit(
        conn, actor=actor, action_type="预测审核沉淀经验并重算", target_obj=draft_id,
        before_val="待人工审核", after_val=f"沉淀规则 {created_rule['rule_id'] if created_rule else '无'}",
        approval_status="已退回重算", notes=fb,
    )
    new_draft = None
    if reorchestrate:
        merged_intent = "；".join([x for x in (draft.get("user_intent", ""), fb) if x])
        new_draft = run_ai_demand_orchestration(
            conn,
            playbook_id=draft.get("playbook_id") or None,
            user_intent=merged_intent,
            factory=draft.get("factory") or "all",
            actor=actor,
            parent_draft_id=draft_id,
        )
    upd = conn.execute("SELECT * FROM demand_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
    return {"draft": _hydrate_draft(upd), "created_rule": created_rule, "published": None, "new_draft": new_draft}
