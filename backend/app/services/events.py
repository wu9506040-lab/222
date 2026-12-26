"""事件驱动需求调整服务：统计基线只读，人工通过带原因的业务事件叠加预测。"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta
from typing import Any

from backend.app.core import llm_client
from backend.app.db.connection import append_audit, now_iso

_UNIT_JIAN_RE = re.compile(r"(\d[\d,.]*)\s*件")


def box_unit(text: Any) -> str:
    """全站展示与写入统一为「箱」：把业务文案中残留的「N 件」规范为「N 箱」。"""
    return _UNIT_JIAN_RE.sub(r"\1 箱", str(text or ""))


def normalize_event_units(conn: sqlite3.Connection) -> int:
    """历史数据一次性纠偏：活动原因与备注中的「N 件」统一为「N 箱」，返回修正条数。"""
    changed = 0
    rows = conn.execute("SELECT event_id, reason, notes FROM demand_events").fetchall()
    for r in rows:
        old_reason = str(r["reason"] or "")
        old_notes = str(r["notes"] or "")
        new_reason = box_unit(old_reason)
        new_notes = box_unit(old_notes)
        if new_reason != old_reason or new_notes != old_notes:
            conn.execute(
                "UPDATE demand_events SET reason = ?, notes = ? WHERE event_id = ?",
                (new_reason, new_notes, r["event_id"]),
            )
            conn.execute(
                "UPDATE event_weekly_impacts SET notes = ? WHERE event_id = ?",
                (new_reason, r["event_id"]),
            )
            changed += 1
    return changed


def _next_event_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT event_id FROM demand_events").fetchall()
    max_n = 0
    for r in rows:
        m = re.search(r"(\d+)$", str(r["event_id"]))
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"E{max_n + 1:02d}"


def _next_todo_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT todo_id FROM review_todos").fetchall()
    max_n = 0
    for r in rows:
        m = re.search(r"(\d+)$", str(r["todo_id"]))
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"R{max_n + 1}"


def _classify_event(text: str) -> tuple[str, list[float], str]:
    """根据业务描述识别事件类型与默认周度幅度分布（用于 AI 草稿推算）。"""
    t = text.strip()
    if any(k in t for k in ("停产", "下市", "下架", "清退")):
        return "停产", [-1.0, -1.0, -1.0, -1.0], "停产标记型事件，对应周次需求归零"
    if any(k in t for k in ("缺货", "断供", "缺料", "延迟", "受限", "超载", "降产", "减产")):
        return "供应/缺货", [-0.15, -0.20, -0.10, -0.05], "供应受限或缺料导致可交付需求下调"
    if any(k in t for k in ("回落", "淡季", "取消", "减少", "下调", "竞品")):
        return "节后回落", [-0.12, -0.15, -0.08, -0.05], "需求回落或分流预期，按梯度温和下调"
    if any(k in t for k in ("上新", "新品", "铺货", "新渠道")):
        return "上新", [0.15, 0.25, 0.20, 0.12], "新品铺货爬坡曲线：前 2 周铺货放量，后 2 周趋稳"
    if any(k in t for k in ("团购", "大单", "定制", "加单", "急单", "项目单", "外贸单")):
        return "大单/团购", [0.22, 0.18, 0.08, 0.0], "一次性大单或团购集中交付，影响集中在前 2 周"
    # 默认促销/直播/活动
    return "促销", [0.18, 0.26, 0.14, 0.06], "促销/直播加档增量，第 2 周达峰后逐步回落"


def _extract_explicit_qty(text: str) -> float | None:
    """若用户文本里明确写了具体件数（如 '+600件' / '减300件' / '增量1200'），提取参考量。"""
    m = re.search(r"([+\-−]?)\s*(\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:件|盒|套)", text)
    if not m:
        return None
    sign = -1.0 if m.group(1) in ("-", "−") or any(k in text for k in ("减", "降", "缺", "少", "下调")) else 1.0
    val = float(m.group(2).replace(",", ""))
    return sign * val


def draft_event_impact(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    reason: str,
    start_week: str | None = None,
    weeks: int = 4,
    version: str | None = None,
) -> dict[str, Any]:
    """根据自然语言业务事件，结合该 SKU 当前生效版本的真实统计基线生成各周调整建议草稿（不落库）。"""
    from backend.app.services import forecasting

    resolved_ver = forecasting._resolve_version(conn, version)
    clean_reason = box_unit(reason.strip())
    if not clean_reason:
        raise ValueError("必须填写业务事件原因，系统拒绝无原因调整（规则 KB-008）")

    sku = conn.execute("SELECT sku_id, sku_name, category FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    if sku is None:
        raise ValueError(f"未找到 SKU：{sku_id}")

    base_rows = conn.execute(
        """
        SELECT week_start, week_end, baseline_qty
        FROM forecast_baseline
        WHERE version = ? AND sku_id = ?
        ORDER BY week_start
        """,
        (resolved_ver, sku_id),
    ).fetchall()
    if not base_rows:
        raise ValueError(f"SKU {sku_id} 在版本 {resolved_ver} 下没有基线预测数据")

    # 定位起始周
    start_idx = 0
    if start_week:
        for i, r in enumerate(base_rows):
            if str(r["week_start"]) >= start_week:
                start_idx = i
                break
    selected = base_rows[start_idx : start_idx + max(1, min(weeks, 12))]

    event_type, ratios, rationale = _classify_event(clean_reason)
    explicit_qty = _extract_explicit_qty(clean_reason)
    ai_mode = "local_heuristic"

    # 若已配置真实大模型，由 LLM 结合基线精准拆解复杂自然语言业务事件
    parsed, mode = llm_client.chat_json(
        conn,
        system_prompt=(
            "你是供应链需求计划 AI 助手。请将用户的中文业务事件描述拆解为未来各周相对于统计基线的变动百分比或件数，"
            "必须保持克制合理，严禁凭空编造外部销量事实。\n"
            '严格输出纯 JSON：{"event_type": "促销|上新|大单/团购|供应/缺货|节后回落|停产", '
            '"rationale": "简明中文拆解理由", "weekly_deltas": [整数增量1, 整数增量2, ...]}'
        ),
        user_prompt=(
            f"SKU: {sku_id} ({sku['sku_name']}, 品类:{sku['category']})\n"
            f"业务描述：{clean_reason}\n"
            f"各周统计基线：{[(str(r['week_start']), round(float(r['baseline_qty'] or 0.0), 1)) for r in selected]}"
        ),
        temperature=0.1,
    )
    llm_deltas: list[float] | None = None
    if parsed and isinstance(parsed.get("weekly_deltas"), list) and len(parsed["weekly_deltas"]) >= len(selected):
        try:
            llm_deltas = [round(float(x)) for x in parsed["weekly_deltas"][: len(selected)]]
            event_type = str(parsed.get("event_type") or event_type)
            rationale = str(parsed.get("rationale") or rationale)
            ai_mode = mode
        except (TypeError, ValueError):
            llm_deltas = None

    weekly_drafts: list[dict[str, Any]] = []
    total_delta = 0.0
    over_threshold_weeks = 0

    for idx, row in enumerate(selected):
        base = float(row["baseline_qty"] or 0.0)
        ratio = ratios[idx] if idx < len(ratios) else ratios[-1]
        if llm_deltas is not None:
            delta = llm_deltas[idx]
        elif explicit_qty is not None and event_type != "停产":
            # 若显式指定了总量/周量，按权重分配或单周应用
            if any(k in clean_reason for k in ("各增", "各减", "每周", "每期")):
                delta = round(explicit_qty)
            else:
                weights = [abs(r) for r in ratios[: len(selected)]]
                w_sum = sum(weights) or 1.0
                delta = round(explicit_qty * (abs(ratio) / w_sum))
        else:
            delta = round(base * ratio)

        # 防止调整后为负数
        if base + delta < 0:
            delta = -round(base)

        pct = round((delta / base) * 100.0, 1) if base > 0 else 0.0
        over = abs(pct) > 50.0
        if over:
            over_threshold_weeks += 1
        total_delta += delta

        weekly_drafts.append(
            {
                "week_start": str(row["week_start"]),
                "week_end": str(row["week_end"]),
                "baseline_qty": round(base, 1),
                "delta_qty": round(delta, 1),
                "suggested_qty": round(base + delta, 1),
                "change_pct": pct,
                "threshold_status": "超阈值" if over else "阈值内",
            }
        )

    return {
        "sku_id": sku_id,
        "sku_name": str(sku["sku_name"]),
        "event_type": event_type,
        "reason": clean_reason,
        "rationale": rationale,
        "ai_mode": ai_mode,
        "total_delta": round(total_delta, 1),
        "over_threshold_weeks": over_threshold_weeks,
        "weeks": weekly_drafts,
        "ai_advice_id": f"AI-{now_iso().replace('-', '').replace(':', '').replace(' ', '-')}",
    }


def submit_event(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    event_type: str,
    reason: str,
    weekly_deltas: list[dict[str, Any]],
    owner: str = "计划员",
    source: str = "AI建议",
    auto_adopt: bool = False,
    ai_advice_id: str = "",
) -> dict[str, Any]:
    """提交业务事件：空原因自动拦截（KB-008）；有原因进待审核或由人工显式采纳。"""
    sku = conn.execute("SELECT sku_id, sku_name FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    if sku is None:
        raise ValueError(f"未找到 SKU：{sku_id}")

    event_id = _next_event_id(conn)
    ts = now_iso()
    clean_reason = box_unit(reason.strip())

    if not weekly_deltas:
        raise ValueError("至少需要提供 1 周的事件影响明细")

    weeks_sorted = sorted(weekly_deltas, key=lambda x: str(x["week_start"]))
    start_wk = str(weeks_sorted[0]["week_start"])
    end_wk = str(weeks_sorted[-1]["week_start"])
    total_impact = round(sum(float(w.get("delta_qty", 0.0)) for w in weeks_sorted), 1)

    # 规则 KB-008：原因为空即拦截，不进入当前预测，并生成审核待办
    if not clean_reason:
        status = "已拦截"
        todo_id = _next_todo_id(conn)
        conn.execute(
            """
            INSERT INTO demand_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                event_id, event_type or "人工调整", sku_id, str(sku["sku_name"]),
                start_wk, end_wk, total_impact, owner, "", ts, source,
                status, todo_id, ai_advice_id, "原因为空被 KB-008 规则拦截",
            ),
        )
        for w in weeks_sorted:
            wk_s = str(w["week_start"])
            wk_e = str(w.get("week_end") or (date.fromisoformat(wk_s) + timedelta(days=6)).isoformat())
            conn.execute(
                """
                INSERT INTO event_weekly_impacts
                (event_id, week_start, week_end, sku_id, delta_qty, status, event_type, notes)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (event_id, wk_s, wk_e, sku_id, float(w.get("delta_qty", 0.0)), status, event_type, "未填原因已拦截"),
            )
        conn.execute(
            """
            INSERT INTO review_todos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                todo_id, "事件拦截", f"{sku_id} 事件 {event_id} 未填原因被拦截", event_id,
                "中", owner, ts, "AI 建议：按 KB-008 拦截，要求补填业务原因后重新提交",
                "待审核", "", "", "", "KB-008 事件原因必填",
            ),
        )
        conn.execute("UPDATE knowledge_rules SET hit_count = hit_count + 1 WHERE rule_id = 'KB-008'")
        append_audit(
            conn, actor=owner, action_type="事件拦截", target_obj=f"{event_id} ({sku_id})",
            before_val="待提交", after_val="已拦截", approval_status="已拦截",
            notes="触发 KB-008：原因为空",
        )
        return {"event_id": event_id, "status": status, "intercepted": True, "review_todo_id": todo_id, "total_impact": total_impact}

    # 检查是否存在超 ±50% 阈值周次（动态读取当前生效版本基线，绝不写死 v1.0）
    from backend.app.services import forecasting

    active_ver = forecasting._resolve_version(conn, None)
    base_lookup = {
        str(r["week_start"]): float(r["baseline_qty"] or 0.0)
        for r in conn.execute(
            "SELECT week_start, baseline_qty FROM forecast_baseline WHERE sku_id = ? AND version = ?",
            (sku_id, active_ver),
        ).fetchall()
    }
    has_over_threshold = False
    for w in weeks_sorted:
        b = base_lookup.get(str(w["week_start"]), 0.0)
        dq = float(w.get("delta_qty", 0.0))
        if b > 0 and abs(dq / b) > 0.5:
            has_over_threshold = True

    # 超阈值强制进入待审核，不得静默自动采纳
    final_status = "已采纳" if (auto_adopt and not has_over_threshold) else "待审核"
    todo_id = ""
    if final_status == "待审核":
        todo_id = _next_todo_id(conn)
        prio = "高" if has_over_threshold else "中"
        advice = (
            f"AI 建议：该事件包含超 ±50% 阈值周次（合计 {total_impact:+.0f} 箱），需人工复核业务依据后再采纳"
            if has_over_threshold
            else f"AI 建议：原因「{clean_reason}」清晰且在 ±50% 阈值内（合计 {total_impact:+.0f} 箱），建议采纳"
        )
        conn.execute(
            """
            INSERT INTO review_todos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                todo_id, "需求事件", f"{sku_id} {event_type}事件待确认（{event_id}）", event_id,
                prio, owner, ts, advice, "待审核", "", "", "", "确认后沉淀事件经验模板",
            ),
        )

    conn.execute(
        """
        INSERT INTO demand_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            event_id, event_type or "促销", sku_id, str(sku["sku_name"]),
            start_wk, end_wk, total_impact, owner, clean_reason, ts, source,
            final_status, todo_id, ai_advice_id,
            "含超±50%阈值周次，强制转待审核" if has_over_threshold else "",
        ),
    )
    for w in weeks_sorted:
        wk_s = str(w["week_start"])
        wk_e = str(w.get("week_end") or (date.fromisoformat(wk_s) + timedelta(days=6)).isoformat())
        conn.execute(
            """
            INSERT INTO event_weekly_impacts
            (event_id, week_start, week_end, sku_id, delta_qty, status, event_type, notes)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (event_id, wk_s, wk_e, sku_id, float(w.get("delta_qty", 0.0)), final_status, event_type, clean_reason),
        )

    _sync_active_version_event_count(conn)
    append_audit(
        conn, actor=owner, action_type="事件录入", target_obj=f"{event_id} ({sku_id})",
        before_val="—", after_val=f"{final_status} ({total_impact:+.0f} 箱)",
        approval_status=final_status, notes=clean_reason,
    )
    return {
        "event_id": event_id,
        "status": final_status,
        "intercepted": False,
        "over_threshold": has_over_threshold,
        "review_todo_id": todo_id,
        "total_impact": total_impact,
    }


def decide_event(
    conn: sqlite3.Connection,
    *,
    event_id: str,
    decision: str,
    actor: str = "计划主管",
    notes: str = "",
) -> dict[str, Any]:
    """人工审核/变更事件状态：adopt(已采纳) / reject(已驳回) / revoke(已撤销)。"""
    row = conn.execute("SELECT * FROM demand_events WHERE event_id = ?", (event_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到事件：{event_id}")

    mapping = {
        "adopt": "已采纳",
        "已采纳": "已采纳",
        "reject": "已驳回",
        "已驳回": "已驳回",
        "revoke": "已撤销",
        "已撤销": "已撤销",
    }
    target_status = mapping.get(decision.strip().lower()) or mapping.get(decision.strip())
    if not target_status:
        raise ValueError(f"不支持的决策动作：{decision}")
    if target_status == "已采纳" and not str(row["reason"] or "").strip():
        raise ValueError("该事件缺少原因（KB-008），不允许采纳")

    old_status = str(row["status"])
    conn.execute(
        "UPDATE demand_events SET status = ?, notes = CASE WHEN ? != '' THEN ? ELSE notes END WHERE event_id = ?",
        (target_status, notes, notes, event_id),
    )
    conn.execute(
        "UPDATE event_weekly_impacts SET status = ? WHERE event_id = ?",
        (target_status, event_id),
    )
    if row["review_todo_id"]:
        conn.execute(
            "UPDATE review_todos SET status = ?, handler = ?, handled_at = ?, conclusion = ? WHERE todo_id = ?",
            (target_status, actor, now_iso(), notes or f"事件已{target_status}", row["review_todo_id"]),
        )

    _sync_active_version_event_count(conn)
    append_audit(
        conn, actor=actor, action_type="事件审核", target_obj=f"{event_id} ({row['sku_id']})",
        before_val=old_status, after_val=target_status, approval_status=target_status,
        notes=notes or str(row["reason"]),
    )
    return {
        "event_id": event_id,
        "sku_id": str(row["sku_id"]),
        "old_status": old_status,
        "new_status": target_status,
        "total_impact": float(row["total_impact"]),
    }


def _sync_active_version_event_count(conn: sqlite3.Connection) -> None:
    cnt_row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM demand_events WHERE status = '已采纳'"
    ).fetchone()
    adopted_cnt = int(cnt_row["cnt"]) if cnt_row else 0
    conn.execute(
        "UPDATE forecast_versions SET event_count = ? WHERE version = (SELECT active_version FROM enterprise_config WHERE id = 1)",
        (adopted_cnt,),
    )


def list_events(
    conn: sqlite3.Connection,
    *,
    sku_id: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM demand_events WHERE 1=1"
    params: list[Any] = []
    if sku_id:
        sql += " AND sku_id = ?"
        params.append(sku_id)
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC, event_id DESC"
    rows = conn.execute(sql, params).fetchall()
    # 附带该事件逐周影响明细（SKU / 影响周次 / 增量），供审批抽屉直接展开
    weeks_by_event: dict[str, list[dict[str, Any]]] = {}
    try:
        for w in conn.execute(
            "SELECT event_id, week_start, week_end, delta_qty FROM event_weekly_impacts ORDER BY week_start"
        ).fetchall():
            weeks_by_event.setdefault(str(w["event_id"]), []).append(
                {
                    "week_start": str(w["week_start"] or ""),
                    "week_end": str(w["week_end"] or ""),
                    "delta_qty": float(w["delta_qty"] or 0.0),
                }
            )
    except Exception:
        weeks_by_event = {}
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["reason"] = box_unit(item.get("reason"))
        item["notes"] = box_unit(item.get("notes"))
        item["weeks"] = weeks_by_event.get(str(item["event_id"]), [])
        out.append(item)
    return out


def update_event(
    conn: sqlite3.Connection,
    *,
    event_id: str,
    event_type: str = "",
    reason: str = "",
    weekly_deltas: list[dict[str, Any]] | None = None,
    actor: str = "需求计划员",
    auto_adopt: bool = False,
) -> dict[str, Any]:
    """编辑商业活动/事件：全生命周期修改周次范围、增量与原因，重新走原因必填与超阈值护栏。"""
    row = conn.execute("SELECT * FROM demand_events WHERE event_id = ?", (event_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到事件：{event_id}")
    if str(row["status"]) in ("已取消", "已驳回", "已拦截"):
        raise ValueError(f"事件当前状态为「{row['status']}」，不可再编辑；请新建活动")
    clean_reason = box_unit(reason.strip())
    if not clean_reason:
        raise ValueError("活动原因必填（KB-008），不允许保存空原因事件")
    deltas = weekly_deltas if weekly_deltas is not None else [
        {"week_start": str(w["week_start"]), "week_end": str(w.get("week_end") or ""), "delta_qty": float(w["delta_qty"])}
        for w in conn.execute("SELECT week_start, week_end, delta_qty FROM event_weekly_impacts WHERE event_id = ?", (event_id,)).fetchall()
    ]
    if not deltas:
        raise ValueError("至少需要保留 1 周的事件影响明细")
    deltas = sorted(deltas, key=lambda x: str(x["week_start"]))
    start_wk = str(deltas[0]["week_start"])
    end_wk = str(deltas[-1]["week_start"])
    total_impact = round(sum(float(w.get("delta_qty", 0.0)) for w in deltas), 1)
    etype = (event_type or str(row["event_type"] or "促销")).strip()

    # 读取当前生效版本基线，计算是否存在超 ±50% 阈值周
    from backend.app.services import forecasting

    active_ver = forecasting._resolve_version(conn, None)
    base_lookup = {
        str(r["week_start"]): float(r["baseline_qty"] or 0.0)
        for r in conn.execute(
            "SELECT week_start, baseline_qty FROM forecast_baseline WHERE sku_id = ? AND version = ?",
            (str(row["sku_id"]), active_ver),
        ).fetchall()
    }
    over_threshold = False
    for w in deltas:
        b = base_lookup.get(str(w["week_start"]), 0.0)
        if b > 0 and abs(float(w.get("delta_qty", 0.0)) / b) > 0.5:
            over_threshold = True
            break
    old_status = str(row["status"])
    final_status = "已采纳" if (auto_adopt and not over_threshold) else ("待审核" if over_threshold or old_status == "已采纳" else old_status)
    if auto_adopt and over_threshold:
        final_status = "待审核"

    conn.execute(
        "UPDATE demand_events SET event_type = ?, reason = ?, start_week = ?, end_week = ?, total_impact = ?, status = ?, notes = ? WHERE event_id = ?",
        (etype, clean_reason, start_wk, end_wk, total_impact, final_status,
         "含超±50%阈值周次，强制转待审核" if over_threshold else "", event_id),
    )
    conn.execute("DELETE FROM event_weekly_impacts WHERE event_id = ?", (event_id,))
    for w in deltas:
        wk_s = str(w["week_start"])
        wk_e = str(w.get("week_end") or (date.fromisoformat(wk_s) + timedelta(days=6)).isoformat())
        conn.execute(
            "INSERT INTO event_weekly_impacts (event_id, week_start, week_end, sku_id, delta_qty, status, event_type, notes) VALUES (?,?,?,?,?,?,?,?)",
            (event_id, wk_s, wk_e, str(row["sku_id"]), float(w.get("delta_qty", 0.0)), final_status, etype, clean_reason),
        )
    _sync_active_version_event_count(conn)
    append_audit(
        conn, actor=actor, action_type="商业活动编辑", target_obj=f"{event_id} ({row['sku_id']})",
        before_val=f"{old_status} · {row['start_week']}~{row['end_week']} · {float(row['total_impact']):+.0f} 箱",
        after_val=f"{final_status} · {start_wk}~{end_wk} · {total_impact:+.0f} 箱", approval_status=final_status, notes=clean_reason,
    )
    return {"event_id": event_id, "status": final_status, "total_impact": total_impact, "over_threshold": over_threshold}


def cancel_event(conn: sqlite3.Connection, *, event_id: str, actor: str = "需求计划员", reason: str = "") -> dict[str, Any]:
    """作废/删除商业活动（软取消，保留审计轨迹，不再计入当前预测）。"""
    row = conn.execute("SELECT * FROM demand_events WHERE event_id = ?", (event_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到事件：{event_id}")
    old_status = str(row["status"])
    conn.execute(
        "UPDATE demand_events SET status = '已取消', notes = ? WHERE event_id = ?",
        (box_unit(reason) or "人工取消商业活动", event_id),
    )
    conn.execute("UPDATE event_weekly_impacts SET status = '已取消' WHERE event_id = ?", (event_id,))
    _sync_active_version_event_count(conn)
    append_audit(
        conn, actor=actor, action_type="商业活动取消", target_obj=f"{event_id} ({row['sku_id']})",
        before_val=old_status, after_val="已取消", approval_status="已取消", notes=reason or f"原影响 {float(row['total_impact']):+.0f} 箱",
    )
    return {"event_id": event_id, "status": "已取消"}
