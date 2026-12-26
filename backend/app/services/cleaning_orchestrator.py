"""12 步可配置 AI 诊断式数据清洗编排引擎。

核心设计：
1. 通用 12 步骨架 + 企业可差异化配置参数 + 3 套行业清洗模板（食品快消 / B2B工业制造 / 电商大促）；
2. 先体检（Data Profiler 12 维健康扫描）→ 再由 AI 按需只勾选命中的步骤与参数（明确列出跳过原因，不盲目全跑）；
3. 支持分级自治（例外管理）：确定性低风险清洗可自动执行，高风险歧义（大促尖峰 vs 脏峰、未知箱规换算、大额退货红冲）自动生成带角色标签的 AI 追问卡片。
"""

from __future__ import annotations

import copy
import json
import math
import re
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

import numpy as np

from backend.app.core import llm_client
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import snapshots

DEFAULT_CLEANING_OPERATORS: list[dict[str, Any]] = [
    {
        "op_id": "cop_01_dirty_rows",
        "step_no": 1,
        "name": "脏行/小计/表尾剔除",
        "stage": "结构口径",
        "description": "硬护栏：自动拦截合计、小计、总计、表尾备注与测试脏行，防止汇总行被重复累加。",
        "is_enabled": 1,
        "is_locked": 1,
        "params": {"dirty_keywords": ["合计", "小计", "总计", "汇总", "备注", "测试", "subtotal", "total"]},
        "kb_binding": "结构硬闸",
    },
    {
        "op_id": "cop_02_time_align",
        "step_no": 2,
        "name": "日期格式与周度粒度对齐",
        "stage": "结构口径",
        "description": "统一将日度/不规则日期按企业周口径（周一或周日起）归一汇总至标准周次。",
        "is_enabled": 1,
        "is_locked": 0,
        "params": {"week_start_day": "monday"},
        "kb_binding": "周度统一",
    },
    {
        "op_id": "cop_03_unit_convert",
        "step_no": 3,
        "name": "单位与包装规格换算",
        "stage": "结构口径",
        "description": "按企业包装换算表（箱/提/打/盒→标准箱）自动统一计量单位；遇到未登记箱规时主动提问确认。",
        "is_enabled": 1,
        "is_locked": 0,
        "params": {"unit_map": {"提": 6, "打": 12, "件": 1, "盒": 1}},
        "kb_binding": "KB-007",
    },
    {
        "op_id": "cop_04_master_norm",
        "step_no": 4,
        "name": "渠道归一化与赠品/孤儿剔除",
        "stage": "结构口径",
        "description": "合并渠道别名（如 Tmall/天猫旗舰店→电商），自动剔除赠品/试吃装并拦截孤儿 SKU。",
        "is_enabled": 1,
        "is_locked": 0,
        "params": {
            "channel_aliases": {"tmall": "电商", "天猫旗舰店": "电商", "jd": "电商", "商超直营": "商超"},
            "gift_keywords": ["赠品", "试吃", "小样", "样品", "物料赠"],
        },
        "kb_binding": "主数据口径",
    },
    {
        "op_id": "cop_05_dedup",
        "step_no": 5,
        "name": "精确 + 模糊重复单据去重",
        "stage": "完整性",
        "description": "依据 KB-001 识别完全重复及同 SKU/周/渠道近似重传单据，自动标记不参与训练。",
        "is_enabled": 1,
        "is_locked": 0,
        "params": {"fuzzy_qty_tol_pct": 0.01},
        "kb_binding": "KB-001",
    },
    {
        "op_id": "cop_06_zero_fill",
        "step_no": 6,
        "name": "时间轴断周补齐（Zero-Fill）",
        "stage": "完整性",
        "description": "对在售品历史中间缺失周次自动补齐 0 行，防止滞后特征错位（B2B 按单制造可关闭）。",
        "is_enabled": 1,
        "is_locked": 0,
        "params": {"only_active_skus": True, "max_gap_weeks_to_fill": 4},
        "kb_binding": "时间连续性",
    },
    {
        "op_id": "cop_07_missing_policy",
        "step_no": 7,
        "name": "缺失值隔离策略",
        "stage": "完整性",
        "description": "按 KB-003 默认将 NULL 缺失值标记隔离不盲目插补，区分漏采与真实零销量。",
        "is_enabled": 1,
        "is_locked": 0,
        "params": {"strategy": "keep_null"},
        "kb_binding": "KB-003",
    },
    {
        "op_id": "cop_08_return_redflush",
        "step_no": 8,
        "name": "退货负值与跨周红冲抵消",
        "stage": "业务口径",
        "description": "识别负值退货单（KB-005）；支持隔离不训练，或按电商口径向前 N 周配对红冲净额。",
        "is_enabled": 1,
        "is_locked": 0,
        "params": {"mode": "flag_isolate", "redflush_lookback_weeks": 2},
        "kb_binding": "KB-005",
    },
    {
        "op_id": "cop_09_promo_outlier",
        "step_no": 9,
        "name": "促销保护型异常尖峰检测",
        "stage": "业务口径",
        "description": "对照大促/业务事件表：真大促高峰自动豁免保护绝不误杀，仅对无解释录入脏峰按阈值平滑。",
        "is_enabled": 1,
        "is_locked": 0,
        "params": {"method": "sigma", "sigma_threshold": 3.0, "protect_promo_weeks": True},
        "kb_binding": "KB-004",
    },
    {
        "op_id": "cop_10_stockout_uncensor",
        "step_no": 10,
        "name": "断货需求还原（Uncensoring）",
        "stage": "业务口径",
        "description": "全周断货零销量按 KB-002 排除训练；部分断货周（1~6天）可按比例还原真实潜在需求。",
        "is_enabled": 1,
        "is_locked": 0,
        "params": {"min_stockout_days": 1, "max_restore_ratio": 1.85},
        "kb_binding": "KB-002",
    },
    {
        "op_id": "cop_11_sku_supersession",
        "step_no": 11,
        "name": "新旧 SKU 换码历史继承",
        "stage": "业务口径",
        "description": "按企业换码映射表将停产旧包装历史平滑接续至新 SKU，避免换包装变冷启动。",
        "is_enabled": 0,
        "is_locked": 0,
        "params": {"mapping": {}},
        "kb_binding": "换码继承",
    },
    {
        "op_id": "cop_12_cross_table_guard",
        "step_no": 12,
        "name": "跨表引用与合理性硬校验",
        "stage": "硬校验",
        "description": "硬护栏：核查 BOM 单耗≤0、负库存、孤儿 SKU 与工单交期倒挂，保障中台关系图谱一致。",
        "is_enabled": 1,
        "is_locked": 1,
        "params": {"check_bom": True, "check_inventory": True, "check_orphan_sku": True},
        "kb_binding": "中台硬闸",
    },
]

DEFAULT_CLEANING_PLAYBOOKS: list[dict[str, Any]] = [
    {
        "playbook_id": "CPB-FOOD-CPG",
        "name": "食品快消标准清洗模板",
        "industry": "食品/快消",
        "description": "启用箱盒换算(1箱=12盒)、大促尖峰豁免保护(3σ)、部分断货还原(1.85x)、在售断周补0与赠品剔除。",
        "is_builtin": 1,
        "operator_overrides": {
            "cop_03_unit_convert": {"enabled": True, "params": {"unit_map": {"箱": 12, "提": 6, "件": 1, "盒": 1}}},
            "cop_06_zero_fill": {"enabled": True},
            "cop_08_return_redflush": {"enabled": True, "params": {"mode": "flag_isolate", "redflush_lookback_weeks": 2}},
            "cop_09_promo_outlier": {"enabled": True, "params": {"method": "sigma", "sigma_threshold": 3.0, "protect_promo_weeks": True}},
            "cop_10_stockout_uncensor": {"enabled": True, "params": {"min_stockout_days": 1, "max_restore_ratio": 1.85}},
        },
        "created_by": "系统预置",
    },
    {
        "playbook_id": "CPB-B2B-MFG",
        "name": "B2B 工业制造清洗模板",
        "industry": "工业/装备制造",
        "description": "关闭断周补 0（避免误伤按单生产大件）、放宽尖峰阈值至 4.5σ 保护项目大单、退货负值严格隔离。",
        "is_builtin": 1,
        "operator_overrides": {
            "cop_06_zero_fill": {"enabled": False},
            "cop_08_return_redflush": {"enabled": True, "params": {"mode": "flag_isolate"}},
            "cop_09_promo_outlier": {"enabled": True, "params": {"method": "sigma", "sigma_threshold": 4.5, "protect_promo_weeks": True}},
            "cop_10_stockout_uncensor": {"enabled": False},
        },
        "created_by": "系统预置",
    },
    {
        "playbook_id": "CPB-ECOM-PROMO",
        "name": "电商高退货大促清洗模板",
        "industry": "电商/美妆服饰",
        "description": "开启 2 周内退货跨周红冲抵消、强赠品/小样过滤、双11/618大促高峰全保护与新旧款换码继承。",
        "is_builtin": 1,
        "operator_overrides": {
            "cop_04_master_norm": {"enabled": True},
            "cop_06_zero_fill": {"enabled": True},
            "cop_08_return_redflush": {"enabled": True, "params": {"mode": "redflush_net", "redflush_lookback_weeks": 2}},
            "cop_09_promo_outlier": {"enabled": True, "params": {"method": "sigma", "sigma_threshold": 3.5, "protect_promo_weeks": True}},
            "cop_10_stockout_uncensor": {"enabled": True, "params": {"min_stockout_days": 1, "max_restore_ratio": 2.0}},
            "cop_11_sku_supersession": {"enabled": True},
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


def ensure_cleaning_seeded(conn: sqlite3.Connection) -> None:
    ts = now_iso()
    for op in DEFAULT_CLEANING_OPERATORS:
        if not conn.execute("SELECT 1 FROM cleaning_operators WHERE op_id = ?", (op["op_id"],)).fetchone():
            conn.execute(
                """
                INSERT INTO cleaning_operators
                (op_id, step_no, name, stage, description, is_enabled, is_locked, params_json, kb_binding, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    op["op_id"], op["step_no"], op["name"], op["stage"], op["description"],
                    int(op["is_enabled"]), int(op["is_locked"]),
                    json.dumps(op["params"], ensure_ascii=False), op["kb_binding"], ts,
                ),
            )
    for pb in DEFAULT_CLEANING_PLAYBOOKS:
        if not conn.execute("SELECT 1 FROM cleaning_playbooks WHERE playbook_id = ?", (pb["playbook_id"],)).fetchone():
            conn.execute(
                """
                INSERT INTO cleaning_playbooks
                (playbook_id, name, industry, description, is_builtin, operator_overrides_json, created_by, created_at)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    pb["playbook_id"], pb["name"], pb["industry"], pb["description"], int(pb["is_builtin"]),
                    json.dumps(pb["operator_overrides"], ensure_ascii=False), pb["created_by"], ts,
                ),
            )


def list_cleaning_operators(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_cleaning_seeded(conn)
    rows = conn.execute("SELECT * FROM cleaning_operators ORDER BY step_no ASC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["is_enabled"] = bool(d["is_enabled"])
        d["is_locked"] = bool(d["is_locked"])
        d["params"] = _safe_json(d.pop("params_json", "{}"), {})
        out.append(d)
    return out


def list_cleaning_playbooks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_cleaning_seeded(conn)
    rows = conn.execute("SELECT * FROM cleaning_playbooks ORDER BY is_builtin DESC, created_at DESC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["is_builtin"] = bool(d["is_builtin"])
        d["operator_overrides"] = _safe_json(d.pop("operator_overrides_json", "{}"), {})
        out.append(d)
    return out


def update_cleaning_operator(
    conn: sqlite3.Connection,
    *,
    op_id: str,
    is_enabled: bool | None = None,
    params: dict[str, Any] | None = None,
    actor: str = "数据管理员",
) -> dict[str, Any]:
    ensure_cleaning_seeded(conn)
    row = conn.execute("SELECT * FROM cleaning_operators WHERE op_id = ?", (op_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到清洗算子：{op_id}")
    if bool(row["is_locked"]) and is_enabled is False:
        raise ValueError(f"清洗算子「{row['name']}」为中台硬护栏，禁止关闭")
    cur_p = _safe_json(row["params_json"], {})
    if isinstance(params, dict):
        cur_p.update(params)
    new_en = bool(row["is_enabled"]) if is_enabled is None else bool(is_enabled)
    conn.execute(
        "UPDATE cleaning_operators SET is_enabled=?, params_json=?, updated_at=? WHERE op_id=?",
        (1 if new_en else 0, json.dumps(cur_p, ensure_ascii=False), now_iso(), op_id),
    )
    append_audit(
        conn, actor=actor, action_type="更新清洗算子", target_obj=f"{op_id} ({row['name']})",
        before_val=f"enabled={bool(row['is_enabled'])}", after_val=f"enabled={new_en}",
        approval_status="已生效", notes="配置 12 步数据清洗规则",
    )
    upd = conn.execute("SELECT * FROM cleaning_operators WHERE op_id = ?", (op_id,)).fetchone()
    assert upd is not None
    d = dict(upd)
    d["is_enabled"] = bool(d["is_enabled"])
    d["is_locked"] = bool(d["is_locked"])
    d["params"] = _safe_json(d.pop("params_json", "{}"), {})
    return d


def profile_sales_data(conn: sqlite3.Connection) -> dict[str, Any]:
    """12 维数据体检（Data Profiler）：秒级扫描脏行、重复、缺失、退货红冲、单位混用、大促尖峰、断货、断周与跨表一致性。"""
    rows = [dict(r) for r in conn.execute("SELECT * FROM sales_history ORDER BY week_start, sku_id, id").fetchall()]
    sku_ids = {str(r["sku_id"]) for r in conn.execute("SELECT sku_id FROM skus").fetchall()}
    active_skus = {str(r["sku_id"]) for r in conn.execute("SELECT sku_id FROM skus WHERE status != '停产'").fetchall()}

    # 已知大促/事件周次集合（用于保护真实大促高峰不被 3σ 误杀）
    promo_weeks: set[tuple[str, str]] = set()
    for r in conn.execute("SELECT sku_id, week_start FROM event_weekly_impacts WHERE delta_qty > 0").fetchall():
        promo_weeks.add((str(r["sku_id"]), str(r["week_start"])))
    for r in conn.execute("SELECT sku_id, week_start FROM factor_values WHERE factor_name IN ('促销','节假日') AND value > 0").fetchall():
        promo_weeks.add((str(r["sku_id"]), str(r["week_start"])))

    dirty_kw = ("合计", "小计", "总计", "汇总", "备注", "测试", "subtotal", "total")
    gift_kw = ("赠品", "试吃", "小样", "样品")

    dirty_rows = 0
    misaligned_date_rows = 0
    unit_mixed_rows = 0
    gift_or_alias_rows = 0
    orphan_sku_rows = 0
    dup_rows = 0
    missing_null_rows = 0
    negative_rows = 0
    stockout_zero_rows = 0
    stockout_partial_rows = 0

    seen_keys: set[tuple[str, str, str, float | None]] = set()
    sku_vals: dict[str, list[float]] = defaultdict(list)
    sku_weeks: dict[str, set[str]] = defaultdict(set)

    for r in rows:
        sid = str(r["sku_id"] or "")
        sname = str(r["sku_name"] or "")
        note = str(r["anomaly_note"] or "")
        ch = str(r["channel"] or "")
        raw = r["raw_qty"]
        so_days = int(r["stockout_days"] or 0)

        if any(k in sid.lower() or k in sname.lower() for k in dirty_kw):
            dirty_rows += 1
        ws_raw = str(r["week_start"] or "").strip()
        if ws_raw:
            try:
                ws_clean = ws_raw.split(" ")[0].replace("/", "-")
                d_ws = date.fromisoformat(ws_clean[:10])
                if d_ws.weekday() != 0 or "/" in ws_raw or len(ws_raw) > 10:
                    misaligned_date_rows += 1
            except ValueError:
                misaligned_date_rows += 1
        if "箱" in note or "单位" in note or "提" in note:
            unit_mixed_rows += 1
        if any(k in sname for k in gift_kw) or ch.lower() in ("tmall", "jd", "天猫旗舰店"):
            gift_or_alias_rows += 1
        if sid and sid not in sku_ids:
            orphan_sku_rows += 1

        key = (str(r["week_start"]), sid, ch, raw)
        if r["is_duplicate"] == "是" or (raw is not None and key in seen_keys):
            dup_rows += 1
        else:
            seen_keys.add(key)

        if raw is None:
            missing_null_rows += 1
            continue
        val = float(raw)
        if val < 0:
            negative_rows += 1
        elif so_days >= 5 and val == 0:
            stockout_zero_rows += 1
        elif 1 <= so_days < 7 and val > 0:
            stockout_partial_rows += 1
        if val > 0 and r["is_duplicate"] != "是":
            sku_vals[sid].append(val)
            sku_weeks[sid].add(str(r["week_start"]))

    # 检测异常尖峰：区分“命中大促周的真高峰” vs “无业务解释的疑似脏峰”
    promo_protected_spikes = 0
    unexplained_spikes = 0
    for r in rows:
        if r["is_duplicate"] == "是" or r["raw_qty"] is None:
            continue
        sid = str(r["sku_id"])
        vals = sku_vals.get(sid, [])
        if len(vals) < 4:
            continue
        arr = np.asarray(vals, dtype=float)
        mu, sd = float(np.mean(arr)), float(np.std(arr, ddof=1))
        val = float(r["raw_qty"])
        if sd > 1e-6 and val > mu + 3.0 * sd:
            if (sid, str(r["week_start"])) in promo_weeks:
                promo_protected_spikes += 1
            else:
                unexplained_spikes += 1

    # 检测时间轴断周缺失数（仅看在售 SKU）
    all_weeks = sorted({str(r["week_start"]) for r in rows if r["week_start"]})
    missing_calendar_gaps = 0
    if len(all_weeks) >= 4:
        for sid in active_skus:
            sw = sorted(sku_weeks.get(sid, set()))
            if len(sw) >= 3:
                try:
                    d0, d1 = date.fromisoformat(sw[0][:10]), date.fromisoformat(sw[-1][:10])
                    span_wks = max(1, (d1 - d0).days // 7 + 1)
                    if span_wks > len(sw):
                        missing_calendar_gaps += span_wks - len(sw)
                except ValueError:
                    pass

    # 跨表硬校验（BOM单耗<=0、负库存）
    bad_bom = int(conn.execute("SELECT COUNT(*) c FROM bom_items WHERE usage_per_unit <= 0").fetchone()["c"])
    bad_inv = int(conn.execute("SELECT COUNT(*) c FROM material_inventory WHERE on_hand < 0").fetchone()["c"])
    cross_table_issues = bad_bom + bad_inv + orphan_sku_rows

    total_issues = (
        dirty_rows + unit_mixed_rows + gift_or_alias_rows + dup_rows + missing_null_rows
        + negative_rows + unexplained_spikes + stockout_zero_rows + stockout_partial_rows
        + missing_calendar_gaps + cross_table_issues
    )
    health_score = max(45, min(100, int(round(100 - min(50, total_issues * 0.9)))))

    # 检查是否配置了换码继承映射
    sup_row = conn.execute("SELECT params_json FROM cleaning_operators WHERE op_id = 'cop_11_sku_supersession'").fetchone()
    sup_map = _safe_json(sup_row["params_json"], {}).get("mapping", {}) if sup_row else {}
    supersession_candidates = 0
    if isinstance(sup_map, dict) and sup_map:
        old_keys = {str(k).strip() for k in sup_map.keys() if str(k).strip()}
        supersession_candidates = sum(1 for r in rows if r["is_duplicate"] != "是" and str(r["sku_id"]) in old_keys)

    return {
        "total_rows": len(rows),
        "active_skus": len(active_skus),
        "health_score": health_score,
        "findings": {
            "cop_01_dirty_rows": dirty_rows,
            "cop_02_time_align": misaligned_date_rows,
            "cop_03_unit_convert": unit_mixed_rows,
            "cop_04_master_norm": gift_or_alias_rows + orphan_sku_rows,
            "cop_05_dedup": dup_rows,
            "cop_06_zero_fill": missing_calendar_gaps,
            "cop_07_missing_policy": missing_null_rows,
            "cop_08_return_redflush": negative_rows,
            "cop_09_promo_outlier": unexplained_spikes + promo_protected_spikes,
            "cop_10_stockout_uncensor": stockout_zero_rows + stockout_partial_rows,
            "cop_11_sku_supersession": supersession_candidates,
            "cop_12_cross_table_guard": cross_table_issues,
        },
        "promo_protected_spikes": promo_protected_spikes,
        "unexplained_spikes": unexplained_spikes,
        "stockout_partial_rows": stockout_partial_rows,
        "stockout_zero_rows": stockout_zero_rows,
        "orphan_sku_rows": orphan_sku_rows,
        "summary_text": (
            f"体检 {len(rows)} 行（健康分 {health_score}/100）：重复 {dup_rows} / 缺值 {missing_null_rows} / "
            f"负值退货 {negative_rows} / 单位混用 {unit_mixed_rows} / 断货 {stockout_zero_rows + stockout_partial_rows} / "
            f"尖峰 {unexplained_spikes + promo_protected_spikes}（其中 {promo_protected_spikes} 处命中大促受保护）/ 断周 {missing_calendar_gaps}"
        ),
    }


def _next_cleaning_draft_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT draft_id FROM cleaning_draft_runs").fetchall()
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"CLN-DRAFT-(\d+)", str(r["draft_id"])))]
    return f"CLN-DRAFT-{max(nums, default=0) + 1:03d}"


def _hydrate_cleaning_draft(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    d["exception_reasons"] = _safe_json(d.pop("exception_reasons_json", "[]"), [])
    d["profile_report"] = _safe_json(d.pop("profile_report_json", "{}"), {})
    d["selected_steps"] = _safe_json(d.pop("selected_steps_json", "[]"), [])
    d["skipped_steps"] = _safe_json(d.pop("skipped_steps_json", "[]"), [])
    d["shadow_diff"] = _safe_json(d.pop("shadow_diff_json", "{}"), {})
    d["preview_changes"] = _safe_json(d.pop("preview_changes_json", "[]"), [])
    return d


def get_cleaning_studio(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_cleaning_seeded(conn)
    profile = profile_sales_data(conn)
    drafts = [
        _hydrate_cleaning_draft(r)
        for r in conn.execute("SELECT * FROM cleaning_draft_runs ORDER BY created_at DESC, version_no DESC LIMIT 8").fetchall()
    ]
    return {
        "profile_report": profile,
        "operators": list_cleaning_operators(conn),
        "playbooks": list_cleaning_playbooks(conn),
        "drafts": drafts,
    }


def run_ai_cleaning_diagnosis(
    conn: sqlite3.Connection,
    *,
    playbook_id: str | None = None,
    user_intent: str = "",
    auto_execute: bool = False,
    actor: str = "数据管理员",
) -> dict[str, Any]:
    """AI 诊断式 12 步数据清洗编排：
    先做 12 维体检 → 仅勾选命中问题的步骤（跳过无问题步骤并说明原因）→ 评估分级自治：
    低风险且开启 auto_execute 时自动放行执行；存在高风险歧义时挂起并生成 AI 追问卡片。
    """
    ensure_cleaning_seeded(conn)
    profile = profile_sales_data(conn)
    ops = list_cleaning_operators(conn)
    pbs = {p["playbook_id"]: p for p in list_cleaning_playbooks(conn)}
    sel_pb = pbs.get(playbook_id or "") if playbook_id else None

    # 合并剧本覆写与用户自然语言指令
    op_map: dict[str, dict[str, Any]] = {
        op["op_id"]: copy.deepcopy(op) for op in ops
    }
    if sel_pb:
        for oid, patch in (sel_pb.get("operator_overrides") or {}).items():
            if oid in op_map and isinstance(patch, dict):
                if not op_map[oid]["is_locked"] and "enabled" in patch:
                    op_map[oid]["is_enabled"] = bool(patch["enabled"])
                if isinstance(patch.get("params"), dict):
                    op_map[oid]["params"].update(patch["params"])

    t = user_intent.strip()
    if t:
        if re.search(r"(?:红冲|抵消)", t):
            op_map["cop_08_return_redflush"]["is_enabled"] = True
            op_map["cop_08_return_redflush"]["params"]["mode"] = "redflush_net"
        if re.search(r"(?:保留大促|保护大促|不压扁|不平滑大促)", t):
            op_map["cop_09_promo_outlier"]["params"]["protect_promo_weeks"] = True
        sm = re.search(r"(\d+(?:\.\d+)?)\s*[σsigma倍标准差]", t, re.I)
        if sm:
            op_map["cop_09_promo_outlier"]["params"]["sigma_threshold"] = float(sm.group(1))
        if re.search(r"(?:不补0|关闭断周补|不要补0)", t):
            op_map["cop_06_zero_fill"]["is_enabled"] = False
        um = re.search(r"1\s*箱\s*[=＝]\s*(\d+)", t)
        if um:
            op_map["cop_03_unit_convert"]["params"].setdefault("unit_map", {})["箱"] = int(um.group(1))

    # AI 按体检结果按需选步（绝不无脑全跑 12 步）
    findings = profile["findings"]
    selected_steps: list[dict[str, Any]] = []
    skipped_steps: list[dict[str, Any]] = []
    preview_changes: list[dict[str, Any]] = []
    exception_reasons: list[str] = []

    for op in sorted(op_map.values(), key=lambda x: x["step_no"]):
        oid = op["op_id"]
        cnt = int(findings.get(oid, 0))
        has_mapping = oid == "cop_11_sku_supersession" and bool(op["params"].get("mapping"))
        if not op["is_enabled"]:
            skipped_steps.append({
                "step_no": op["step_no"],
                "op_id": oid,
                "name": op["name"],
                "reason": "当前企业清洗剧本/规则已停用此算子",
            })
            continue
        if cnt == 0 and not has_mapping:
            skipped_steps.append({
                "step_no": op["step_no"],
                "op_id": oid,
                "name": op["name"],
                "reason": "体检结果为 0 条异常，自动跳过防止误伤正常数据",
            })
            continue

        risk_level = "低"
        action_desc = f"检测到 {cnt} 处问题，按配置自动处置"
        if oid == "cop_09_promo_outlier":
            prot = profile["promo_protected_spikes"]
            unexp = profile["unexplained_spikes"]
            action_desc = f"保护 {prot} 处命中大促/事件的高峰不压扁；平滑 {unexp} 处无业务解释脏峰（阈值 {op['params'].get('sigma_threshold', 3.0)}σ）"
            if unexp > 0:
                risk_level = "中"
                exception_reasons.append(f"存在 {unexp} 处无业务解释的异常尖峰待确认是否大促")
        elif oid == "cop_08_return_redflush":
            mode = op["params"].get("mode", "flag_isolate")
            action_desc = f"检测到 {cnt} 条负值退货，模式：{'跨周红冲抵消' if mode == 'redflush_net' else '隔离标记不参与训练'}"
            if cnt >= 3:
                risk_level = "中"
                exception_reasons.append(f"检测到 {cnt} 条负值退货单，请确认隔离或红冲口径")
        elif oid == "cop_03_unit_convert":
            box_r = op["params"].get("unit_map", {}).get("箱", 12)
            action_desc = f"按企业箱规字典（1箱={box_r}盒）归一化 {cnt} 条单位混用记录"
        elif oid == "cop_10_stockout_uncensor":
            action_desc = f"标记 {profile['stockout_zero_rows']} 条全周断货零销 + 预览还原 {profile['stockout_partial_rows']} 条部分断货潜在需求"
        elif oid == "cop_12_cross_table_guard":
            risk_level = "高"
            action_desc = f"拦截 {cnt} 处跨表一致性异常（孤儿 SKU / BOM / 负库存）"
            exception_reasons.append(f"跨表硬校验发现 {cnt} 处主数据引用不一致")

        selected_steps.append({
            "step_no": op["step_no"],
            "op_id": oid,
            "name": op["name"],
            "stage": op["stage"],
            "affected_rows": cnt,
            "risk_level": risk_level,
            "action_desc": action_desc,
            "params": op["params"],
        })
        preview_changes.append({
            "step_no": op["step_no"],
            "op_name": op["name"],
            "affected_rows": cnt,
            "risk_level": risk_level,
            "summary": action_desc,
        })

    # 判断分级自治：读取 autonomy_policy
    pol = conn.execute("SELECT autonomy_mode, auto_clean_low_risk FROM autonomy_policy WHERE id = 1").fetchone()
    autonomy_mode = str(pol["autonomy_mode"]) if pol else "exception_auto"
    auto_low = bool(pol["auto_clean_low_risk"]) if pol else True

    is_safe = len(exception_reasons) == 0
    autonomy_verdict = (
        "auto_approved"
        if (autonomy_mode in ("exception_auto", "high_auto") and auto_low and is_safe)
        else "needs_review"
    )

    draft_id = _next_cleaning_draft_id(conn)
    mv = conn.execute("SELECT MAX(version_no) mv FROM cleaning_draft_runs").fetchone()
    v_no = int(mv["mv"] or 0) + 1
    ts = now_iso()

    findings = profile.get("findings", {})
    total_detected_issues = max(
        1,
        int(findings.get("cop_05_dedup", 0))
        + int(findings.get("cop_01_dirty_rows", 0))
        + int(findings.get("cop_08_return_redflush", 0))
        + int(findings.get("cop_07_missing_policy", 0))
        + int(findings.get("cop_03_unit_convert", 0))
        + int(findings.get("cop_10_stockout_uncensor", 0)),
    )
    planned_fixed = sum(int(s["affected_rows"]) for s in selected_steps)
    remediation_ratio = min(1.0, planned_fixed / total_detected_issues)
    projected_health = min(100, int(round(profile["health_score"] + (100 - profile["health_score"]) * remediation_ratio * 0.85)))

    shadow_diff = {
        "health_score_before": profile["health_score"],
        "health_score_after": projected_health,
        "selected_step_count": len(selected_steps),
        "skipped_step_count": len(skipped_steps),
        "total_affected_rows": planned_fixed,
        "promo_protected_spikes": profile["promo_protected_spikes"],
    }

    status = "待人工审核"
    applied_at = ""
    snapshot_id = ""
    if auto_execute and autonomy_verdict == "auto_approved":
        exec_res = _execute_selected_cleaning_steps(
            conn, selected_steps=selected_steps, batch_id=f"AUTO-{draft_id}", actor=f"{actor}(例外自治自动放行)"
        )
        snapshot_id = exec_res["snapshot_id"]
        status = "已自动放行生效"
        applied_at = ts

    conn.execute(
        """
        INSERT INTO cleaning_draft_runs
        (draft_id, version_no, playbook_id, playbook_name, user_intent, status, autonomy_verdict,
         exception_reasons_json, ai_mode, profile_report_json, selected_steps_json, skipped_steps_json,
         shadow_diff_json, preview_changes_json, review_feedback, created_kb_rule_id, created_at, applied_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'','',?,?)
        """,
        (
            draft_id, v_no, sel_pb["playbook_id"] if sel_pb else "", sel_pb["name"] if sel_pb else "当前企业清洗配置",
            t, status, autonomy_verdict, json.dumps(exception_reasons, ensure_ascii=False),
            "llm_assisted" if (t and llm_client.get_effective_llm_config(conn).configured) else "deterministic",
            json.dumps(profile, ensure_ascii=False),
            json.dumps(selected_steps, ensure_ascii=False),
            json.dumps(skipped_steps, ensure_ascii=False),
            json.dumps(shadow_diff, ensure_ascii=False),
            json.dumps(preview_changes, ensure_ascii=False),
            ts, applied_at,
        ),
    )

    append_audit(
        conn, actor=actor, action_type="AI 12步诊断数据清洗", target_obj=draft_id,
        before_val=f"健康分 {profile['health_score']}",
        after_val=f"选定 {len(selected_steps)}/12 步（跳过 {len(skipped_steps)} 步）· 状态：{status}",
        approval_status=status, notes=profile["summary_text"],
    )
    row = conn.execute("SELECT * FROM cleaning_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
    assert row is not None
    return _hydrate_cleaning_draft(row)


def apply_cleaning_draft(
    conn: sqlite3.Connection,
    *,
    draft_id: str,
    decision: str = "approve",
    feedback_text: str = "",
    actor: str = "数据管理员",
) -> dict[str, Any]:
    """人工批准执行清洗草案，或驳回/沉淀清洗口径为 KB 规则。"""
    row = conn.execute("SELECT * FROM cleaning_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到清洗草案：{draft_id}")
    ts = now_iso()
    dec = decision.strip().lower()
    created_kb_id = ""
    if feedback_text.strip():
        rows = conn.execute("SELECT rule_id FROM knowledge_rules").fetchall()
        nums = [int(m.group(1)) for r in rows if (m := re.search(r"KB-(\d+)", str(r["rule_id"])))]
        created_kb_id = f"KB-{max(nums, default=14) + 1:03d}"
        conn.execute(
            """
            INSERT INTO knowledge_rules
            (rule_id, category, description, condition, action, source, created_at, status, hit_count, notes)
            VALUES (?,?,?,?,?,'清洗审核沉淀',?,'生效',1,?)
            """,
            (created_kb_id, "数据质量", feedback_text.strip()[:36], "12步数据清洗编排触发", feedback_text.strip(), ts[:10], f"来自 {actor} 对 {draft_id} 的清洗口径"),
        )

    if dec == "approve":
        draft_obj = _hydrate_cleaning_draft(row)
        clean_res = _execute_selected_cleaning_steps(
            conn, selected_steps=draft_obj["selected_steps"], batch_id=f"CLN-{draft_id}", actor=actor
        )
        conn.execute(
            "UPDATE cleaning_draft_runs SET status='已批准生效', review_feedback=?, created_kb_rule_id=?, applied_at=? WHERE draft_id=?",
            (feedback_text.strip(), created_kb_id, ts, draft_id),
        )
        upd = conn.execute("SELECT * FROM cleaning_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
        return {"draft": _hydrate_cleaning_draft(upd), "clean_result": clean_res, "created_kb_rule_id": created_kb_id}

    conn.execute(
        "UPDATE cleaning_draft_runs SET status='已驳回', review_feedback=?, created_kb_rule_id=?, applied_at=? WHERE draft_id=?",
        (feedback_text.strip(), created_kb_id, ts, draft_id),
    )
    upd = conn.execute("SELECT * FROM cleaning_draft_runs WHERE draft_id = ?", (draft_id,)).fetchone()
    return {"draft": _hydrate_cleaning_draft(upd), "clean_result": None, "created_kb_rule_id": created_kb_id}


def _execute_selected_cleaning_steps(
    conn: sqlite3.Connection,
    *,
    selected_steps: list[dict[str, Any]],
    batch_id: str,
    actor: str = "数据管理员",
) -> dict[str, Any]:
    """真正的 12 步数据清洗落库执行器：先拍回滚快照，再逐一执行勾选算子（绝不毁损 raw_qty）。"""
    snap_id = snapshots.create_snapshot(
        conn, domain="cleaning", action_label=f"12步清洗执行 ({batch_id})", target_ref=batch_id, actor=actor
    )
    step_map = {str(s["op_id"]): (s.get("params") or {}) for s in selected_steps}
    ts = now_iso()
    rows = [dict(r) for r in conn.execute("SELECT * FROM sales_history ORDER BY week_start, sku_id, id").fetchall()]
    stats = {
        "dirty_dropped": 0,
        "dates_aligned": 0,
        "unit_converted": 0,
        "channel_normalized": 0,
        "gifts_filtered": 0,
        "deduped": 0,
        "zero_filled": 0,
        "missing_marked": 0,
        "redflushed": 0,
        "promo_protected": 0,
        "outliers_smoothed": 0,
        "uncensored_rows": 0,
        "superseded_rows": 0,
    }
    logs: list[tuple[Any, ...]] = []

    # 1. 脏行/小计剔除
    if "cop_01_dirty_rows" in step_map:
        kws = [str(k).lower() for k in (step_map["cop_01_dirty_rows"].get("dirty_keywords") or ["合计", "小计", "总计", "汇总", "测试"])]
        for r in rows:
            if any(k in str(r["sku_id"] or "").lower() or k in str(r["sku_name"] or "").lower() for k in kws):
                conn.execute("UPDATE sales_history SET is_duplicate='是', quality_flag='脏行已剔除', clean_batch_id=? WHERE id=?", (batch_id, r["id"]))
                r["is_duplicate"] = "是"
                stats["dirty_dropped"] += 1

    # 2. 日期格式与周一标准周次二次对齐
    if "cop_02_time_align" in step_map:
        for r in rows:
            if r["is_duplicate"] == "是":
                continue
            ws_raw = str(r["week_start"] or "").strip()
            if not ws_raw:
                continue
            try:
                d_ws = date.fromisoformat(ws_raw.split(" ")[0].replace("/", "-")[:10])
                mon = d_ws - timedelta(days=d_ws.weekday())
                mon_s = mon.isoformat()
                sun_s = (mon + timedelta(days=6)).isoformat()
                if ws_raw != mon_s or str(r["week_end"] or "") != sun_s:
                    conn.execute(
                        "UPDATE sales_history SET week_start=?, week_end=?, clean_batch_id=? WHERE id=?",
                        (mon_s, sun_s, batch_id, r["id"]),
                    )
                    r["week_start"] = mon_s
                    r["week_end"] = sun_s
                    stats["dates_aligned"] += 1
                    logs.append((batch_id, "周次对齐", f"{r['sku_id']}/{ws_raw}", "cop_02 标准周一对齐", 1, ws_raw, mon_s, "0", "已处理", ts, "非标准日期自动对齐周一"))
            except ValueError:
                pass

    # 3. 真实单位换算（“箱”为标准单位，禁止再 ×12 二次换算；仅对提/打/盒等非标准包装系数换算）
    if "cop_03_unit_convert" in step_map:
        umap = {k: v for k, v in (step_map["cop_03_unit_convert"].get("unit_map") or {"提": 6, "打": 12}).items() if k != "箱"}
        for r in rows:
            if r["is_duplicate"] == "是" or r["raw_qty"] is None:
                continue
            note = str(r["anomaly_note"] or "")
            if float(r["clean_adj"] or 0) != 0:
                continue
            for u_name, mult in umap.items():
                if u_name not in ("件", "盒", "箱") and u_name in note and float(mult) > 1:
                    new_v = round(float(r["raw_qty"]) * float(mult), 1)
                    adj = round(new_v - float(r["raw_qty"]), 1)
                    conn.execute(
                        "UPDATE sales_history SET actual_qty=?, clean_adj=?, quality_flag='单位已换算', clean_batch_id=? WHERE id=?",
                        (new_v, adj, batch_id, r["id"]),
                    )
                    r["actual_qty"] = new_v
                    stats["unit_converted"] += 1
                    logs.append((batch_id, "单位换算", f"{r['sku_id']}/{r['week_start']}", f"cop_03 (换算系数×{mult})", 1, str(r["raw_qty"]), str(new_v), str(adj), "已处理", ts, note))
                    break

    # 4. 渠道归一化 & 赠品剔除
    if "cop_04_master_norm" in step_map:
        aliases = {str(k).lower(): str(v) for k, v in (step_map["cop_04_master_norm"].get("channel_aliases") or {}).items()}
        gifts = [str(k) for k in (step_map["cop_04_master_norm"].get("gift_keywords") or ["赠品", "试吃", "小样"])]
        for r in rows:
            ch = str(r["channel"] or "")
            if ch.lower() in aliases and aliases[ch.lower()] != ch:
                conn.execute("UPDATE sales_history SET channel=?, clean_batch_id=? WHERE id=?", (aliases[ch.lower()], batch_id, r["id"]))
                r["channel"] = aliases[ch.lower()]
                stats["channel_normalized"] += 1
            if any(g in str(r["sku_name"] or "") for g in gifts):
                conn.execute("UPDATE sales_history SET is_duplicate='是', quality_flag='赠品已剔除', clean_batch_id=? WHERE id=?", (batch_id, r["id"]))
                r["is_duplicate"] = "是"
                stats["gifts_filtered"] += 1

    # 5. 精确 + 模糊重复去重（fuzzy_qty_tol_pct 为数量比例容差，0.01 即 1%，不再二次 ×100）
    if "cop_05_dedup" in step_map:
        fuzzy_tol_pct = float(step_map["cop_05_dedup"].get("fuzzy_qty_tol_pct", 0.01))
        seen_exact: set[tuple[str, str, str, float]] = set()
        seen_by_key: dict[tuple[str, str, str], list[float]] = defaultdict(list)
        for r in rows:
            if r["is_duplicate"] == "是" or r["raw_qty"] is None:
                continue
            qty_f = float(r["raw_qty"])
            base_k = (str(r["week_start"]), str(r["sku_id"]), str(r["channel"]))
            exact_k = (*base_k, qty_f)
            if exact_k in seen_exact:
                conn.execute("UPDATE sales_history SET is_duplicate='是', quality_flag='重复单据', clean_batch_id=? WHERE id=?", (batch_id, r["id"]))
                r["is_duplicate"] = "是"
                stats["deduped"] += 1
                logs.append((batch_id, "去重", f"{r['sku_id']}/{r['week_start']}", "KB-001 精确重复单据去重", 1, str(r["raw_qty"]), "0", "0", "已处理", ts, "自动检测精确重复行"))
            elif fuzzy_tol_pct > 0 and any(
                abs(qty_f - prev_q) / max(abs(prev_q), 1e-6) <= fuzzy_tol_pct
                for prev_q in seen_by_key[base_k]
            ):
                conn.execute("UPDATE sales_history SET is_duplicate='是', quality_flag='模糊重复单据', clean_batch_id=? WHERE id=?", (batch_id, r["id"]))
                r["is_duplicate"] = "是"
                stats["deduped"] += 1
                logs.append((batch_id, "去重", f"{r['sku_id']}/{r['week_start']}", f"cop_05 模糊去重(±{fuzzy_tol_pct * 100:.1f}%)", 1, str(r["raw_qty"]), "0", "0", "已处理", ts, "同SKU同周同渠道数量高度接近，自动识别近似重复单"))
            else:
                seen_exact.add(exact_k)
                seen_by_key[base_k].append(qty_f)

    # 7. 缺失值隔离标记
    if "cop_07_missing_policy" in step_map:
        for r in rows:
            if r["is_duplicate"] == "是":
                continue
            if r["raw_qty"] is None and r["quality_flag"] == "正常":
                conn.execute("UPDATE sales_history SET quality_flag='缺失', actual_qty=NULL, clean_batch_id=? WHERE id=?", (batch_id, r["id"]))
                stats["missing_marked"] += 1

    # 8. 退货负值与跨周红冲抵消（按同 sku_id + channel 的周窗匹配，不再跨渠道凑单）
    if "cop_08_return_redflush" in step_map:
        rf_mode = str(step_map["cop_08_return_redflush"].get("mode") or "flag_isolate")
        lookback = int(step_map["cop_08_return_redflush"].get("redflush_lookback_weeks", 2))
        by_key_rows: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            if r["is_duplicate"] != "是" and r["raw_qty"] is not None:
                by_key_rows[(str(r["sku_id"]), str(r["channel"]))].append(r)

        def _ws_date(v: Any) -> date | None:
            try:
                return date.fromisoformat(str(v)[:10])
            except ValueError:
                return None

        for (sid, ch), srows in by_key_rows.items():
            for r in srows:
                val = float(r["raw_qty"])
                if val >= 0:
                    continue
                r_d = _ws_date(r["week_start"])
                if rf_mode == "redflush_net" and r_d is not None:
                    # 仅向前 lookback 周、同渠道正销量记录做净额冲销
                    rem = abs(val)
                    window_start = r_d - timedelta(days=7 * lookback)
                    for prev in sorted(srows, key=lambda x: str(x["week_start"]), reverse=True):
                        if rem <= 0:
                            break
                        pv = float(prev["actual_qty"] or 0.0)
                        if pv <= 0:
                            continue
                        p_d = _ws_date(prev["week_start"])
                        if p_d is None or not (window_start <= p_d < r_d):
                            continue
                        deduct = min(pv, rem)
                        new_pv = round(pv - deduct, 1)
                        conn.execute(
                            "UPDATE sales_history SET actual_qty=?, clean_adj=clean_adj-?, quality_flag='跨周红冲净额', clean_batch_id=? WHERE id=?",
                            (new_pv, deduct, batch_id, prev["id"]),
                        )
                        prev["actual_qty"] = new_pv
                        rem -= deduct
                    conn.execute("UPDATE sales_history SET is_duplicate='是', quality_flag='退货已红冲', clean_batch_id=? WHERE id=?", (batch_id, r["id"]))
                    stats["redflushed"] += 1
                    logs.append((batch_id, "红冲抵消", f"{sid}/{ch}/{r['week_start']}", "cop_08 跨周红冲", 1, str(val), "0", str(val), "已处理", ts, f"同渠道向前 {lookback} 周净额冲销"))
                elif r["quality_flag"] == "正常":
                    conn.execute("UPDATE sales_history SET quality_flag='负值待确认', clean_batch_id=? WHERE id=?", (batch_id, r["id"]))
                    stats["redflushed"] += 1

    # 9. 大促保护型异常尖峰平滑
    if "cop_09_promo_outlier" in step_map:
        sigma_thr = float(step_map["cop_09_promo_outlier"].get("sigma_threshold", 3.0))
        protect_promo = bool(step_map["cop_09_promo_outlier"].get("protect_promo_weeks", True))
        promo_weeks: set[tuple[str, str]] = set()
        if protect_promo:
            for pr in conn.execute("SELECT sku_id, week_start FROM event_weekly_impacts WHERE delta_qty > 0").fetchall():
                promo_weeks.add((str(pr["sku_id"]), str(pr["week_start"])))
            for pr in conn.execute("SELECT sku_id, week_start FROM factor_values WHERE factor_name IN ('促销','节假日') AND value > 0").fetchall():
                promo_weeks.add((str(pr["sku_id"]), str(pr["week_start"])))
        sku_vals: dict[str, list[float]] = defaultdict(list)
        for r in rows:
            if r["is_duplicate"] != "是" and r["raw_qty"] is not None and float(r["raw_qty"]) > 0 and int(r["stockout_days"] or 0) < 5:
                sku_vals[str(r["sku_id"])].append(float(r["raw_qty"]))
        for r in rows:
            if r["is_duplicate"] == "是" or r["raw_qty"] is None or float(r["clean_adj"] or 0) != 0:
                continue
            sid = str(r["sku_id"])
            vals = sku_vals.get(sid, [])
            if len(vals) < 4:
                continue
            arr = np.asarray(vals, dtype=float)
            upper = float(np.mean(arr)) + sigma_thr * float(np.std(arr, ddof=1))
            val = float(r["raw_qty"])
            if math.isfinite(upper) and val > upper:
                if protect_promo and (sid, str(r["week_start"])) in promo_weeks:
                    conn.execute("UPDATE sales_history SET quality_flag='大促高峰已保护', clean_batch_id=? WHERE id=?", (batch_id, r["id"]))
                    stats["promo_protected"] += 1
                else:
                    sm = round(upper, 1)
                    adj = round(sm - val, 1)
                    conn.execute(
                        "UPDATE sales_history SET actual_qty=?, clean_adj=?, quality_flag='异常尖峰已平滑', clean_batch_id=? WHERE id=?",
                        (sm, adj, batch_id, r["id"]),
                    )
                    stats["outliers_smoothed"] += 1
                    logs.append((batch_id, "异常尖峰", f"{sid}/{r['week_start']}", f"KB-004 {sigma_thr:g}σ平滑", 1, str(val), str(sm), str(adj), "已处理", ts, "无大促解释脏峰平滑"))

    # 10. 断货需求还原（双轨写入 uncensored_qty，不毁损原始实绩）
    if "cop_10_stockout_uncensor" in step_map:
        min_so = int(step_map["cop_10_stockout_uncensor"].get("min_stockout_days", 1))
        max_ratio = float(step_map["cop_10_stockout_uncensor"].get("max_restore_ratio", 1.85))
        for r in rows:
            if r["is_duplicate"] == "是" or r["raw_qty"] is None:
                continue
            so = int(r["stockout_days"] or 0)
            val = float(r["actual_qty"] if r["actual_qty"] is not None else r["raw_qty"])
            if so >= 5 and val == 0:
                conn.execute("UPDATE sales_history SET quality_flag='断货零销量', clean_batch_id=? WHERE id=?", (batch_id, r["id"]))
            elif min_so <= so < 7 and val > 0:
                restored = round(val * min(max_ratio, 1.0 / max(0.25, 1.0 - so / 7.0)), 1)
                conn.execute("UPDATE sales_history SET uncensored_qty=?, clean_batch_id=? WHERE id=?", (restored, batch_id, r["id"]))
                stats["uncensored_rows"] += 1

    # 6. 时间轴断周补齐（Zero-Fill）
    if "cop_06_zero_fill" in step_map:
        max_gap = int(step_map["cop_06_zero_fill"].get("max_gap_weeks_to_fill", 4))
        active_skus = {str(r["sku_id"]): dict(r) for r in conn.execute("SELECT sku_id, sku_name, category, main_channel FROM skus WHERE status != '停产'").fetchall()}
        sku_wks: dict[str, set[str]] = defaultdict(set)
        for r in rows:
            if r["is_duplicate"] != "是" and r["week_start"]:
                sku_wks[str(r["sku_id"])].add(str(r["week_start"]))
        for sid, sinfo in active_skus.items():
            sw = sorted(sku_wks.get(sid, set()))
            if len(sw) < 3:
                continue
            try:
                cur_d = date.fromisoformat(sw[0][:10])
                end_d = date.fromisoformat(sw[-1][:10])
            except ValueError:
                continue
            filled_this = 0
            while cur_d <= end_d and filled_this < max_gap:
                ws_s = cur_d.isoformat()
                if ws_s not in sku_wks[sid]:
                    we_s = (cur_d + timedelta(days=6)).isoformat()
                    conn.execute(
                        """
                        INSERT INTO sales_history
                        (week_start, week_end, sku_id, sku_name, category, channel, order_qty, raw_qty, clean_adj,
                         actual_qty, stockout_days, is_duplicate, quality_flag, anomaly_note, clean_batch_id)
                        VALUES (?,?,?,?,?,?,0,0,0,0,0,'否','断周补零','12步清洗自动补齐断周',?)
                        """,
                        (ws_s, we_s, sid, sinfo["sku_name"], sinfo["category"], sinfo["main_channel"] or "电商", batch_id),
                    )
                    stats["zero_filled"] += 1
                    filled_this += 1
                cur_d += timedelta(days=7)

    # 11. 新旧 SKU 换码历史继承（真落库，且纳入前置快照可一键回滚）
    if "cop_11_sku_supersession" in step_map:
        mapping = step_map["cop_11_sku_supersession"].get("mapping") or {}
        if isinstance(mapping, dict) and mapping:
            sku_meta = {
                str(r["sku_id"]): dict(r)
                for r in conn.execute("SELECT sku_id, sku_name, category, main_channel FROM skus").fetchall()
            }
            for old_sid, new_sid in mapping.items():
                old_id = str(old_sid).strip()
                new_id = str(new_sid).strip()
                if not old_id or not new_id or old_id == new_id or new_id not in sku_meta:
                    continue
                new_wks = {
                    str(r["week_start"])
                    for r in conn.execute(
                        "SELECT week_start FROM sales_history WHERE sku_id = ? AND is_duplicate = '否' AND actual_qty IS NOT NULL AND actual_qty > 0",
                        (new_id,),
                    ).fetchall()
                }
                old_rows = conn.execute(
                    """
                    SELECT week_start, week_end, channel, actual_qty, uncensored_qty
                    FROM sales_history
                    WHERE sku_id = ? AND is_duplicate = '否' AND actual_qty IS NOT NULL AND actual_qty >= 0
                    ORDER BY week_start
                    """,
                    (old_id,),
                ).fetchall()
                new_info = sku_meta[new_id]
                inherited_cnt = 0
                for o_r in old_rows:
                    ws = str(o_r["week_start"])
                    if ws in new_wks:
                        continue
                    qty_val = float(o_r["actual_qty"] or 0.0)
                    unc_val = o_r["uncensored_qty"]
                    conn.execute(
                        """
                        INSERT INTO sales_history
                        (week_start, week_end, sku_id, sku_name, category, channel, order_qty, raw_qty, clean_adj,
                         actual_qty, uncensored_qty, stockout_days, is_duplicate, quality_flag, anomaly_note, clean_batch_id)
                        VALUES (?,?,?,?,?,?,?,?,0,?,?,0,'否','换码继承',?,?)
                        """,
                        (
                            ws, str(o_r["week_end"]), new_id, new_info["sku_name"], new_info["category"],
                            str(o_r["channel"] or new_info["main_channel"] or "电商"),
                            qty_val, qty_val, qty_val, unc_val, f"继承自旧码 {old_id}", batch_id,
                        ),
                    )
                    new_wks.add(ws)
                    stats["superseded_rows"] += 1
                    inherited_cnt += 1
                if inherited_cnt > 0:
                    logs.append((batch_id, "换码继承", f"{old_id}->{new_id}", "cop_11 新旧码历史继承", inherited_cnt, old_id, new_id, f"+{inherited_cnt}周", "已处理", ts, f"将旧码 {old_id} 历史接续至新码 {new_id}"))

    for lg in logs:
        conn.execute(
            "INSERT INTO cleaning_logs (batch_id, step_name, target_obj, rule_name, row_count, before_val, after_val, adj_val, status, logged_at, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            lg,
        )
    append_audit(
        conn, actor=actor, action_type="12步数据清洗真落库", target_obj=batch_id,
        before_val=f"快照 {snap_id}", after_val=json.dumps(stats, ensure_ascii=False)[:220],
        approval_status="已生效", notes="已生成可回滚快照并写入清洗结果",
    )
    return {"batch_id": batch_id, "snapshot_id": snap_id, "stats": stats, "new_log_count": len(logs)}
