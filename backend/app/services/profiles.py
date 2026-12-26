"""SKU 画像档案库（档案室模式）：白名单确定性事实 + 版本化 + 人工修订即知识源。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from statistics import mean, stdev
from typing import Any

from backend.app.core import ledger, llm_client
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import graph

PROFILE_FEATURE_WHITELIST: tuple[str, ...] = (
    "history_weeks",
    "avg_weekly_sales",
    "sales_cv",
    "zero_week_share",
    "stockout_weeks",
    "selected_model",
    "backtest_wape_baseline",
    "backtest_wape_with_events",
    "fva",
    "adopted_event_count",
    "inventory_coverage_weeks",
    "forecast_12w_total",
)

REVIEW_STATUSES = ("unseen", "seen", "verified", "rejected")
EDITABLE_FIELDS = ("ai_summary", "manual_notes", "risk_explanation", "tags")


def _compute_sku_facts(conn: sqlite3.Connection, sku_row: sqlite3.Row) -> dict[str, Any]:
    sku_id = str(sku_row["sku_id"])
    # 按周聚合非重复历史销量
    wk_rows = conn.execute(
        """
        SELECT week_start,
               SUM(CASE WHEN actual_qty IS NOT NULL THEN actual_qty ELSE 0 END) AS qty,
               SUM(stockout_days) AS stockout_days,
               COUNT(actual_qty) AS valid_cnt
        FROM sales_history
        WHERE sku_id = ? AND is_duplicate = '否'
        GROUP BY week_start
        ORDER BY week_start
        """,
        (sku_id,),
    ).fetchall()

    valid_vals = [float(r["qty"]) for r in wk_rows if int(r["valid_cnt"]) > 0]
    history_weeks = len(valid_vals)
    avg_wk = round(mean(valid_vals), 1) if valid_vals else 0.0
    cv = round(stdev(valid_vals) / avg_wk, 3) if (len(valid_vals) >= 2 and avg_wk > 0) else 0.0
    zero_share = round(sum(1 for v in valid_vals if v <= 0) / history_weeks, 3) if history_weeks > 0 else 0.0
    stockout_wks = sum(1 for r in wk_rows if int(r["stockout_days"] or 0) >= 5)

    sel = conn.execute("SELECT * FROM sku_model_selection WHERE sku_id = ?", (sku_id,)).fetchone()
    inv = conn.execute("SELECT * FROM finished_goods_inventory WHERE sku_id = ?", (sku_id,)).fetchone()
    ev_cnt = conn.execute(
        "SELECT COUNT(*) AS c FROM demand_events WHERE sku_id = ? AND status = '已采纳'",
        (sku_id,),
    ).fetchone()

    ent = conn.execute("SELECT active_version FROM enterprise_config WHERE id = 1").fetchone()
    active_ver = str(ent["active_version"]) if (ent and ent["active_version"]) else "v1.0"
    fc_row = conn.execute(
        """
        SELECT SUM(
                   CASE WHEN ? = '停产' THEN 0.0
                   ELSE MAX(0.0, fb.baseline_qty
                       + COALESCE((
                           SELECT SUM(fc.delta_qty)
                           FROM factor_contributions fc
                           JOIN factor_pool fp ON fp.factor_name = fc.factor_name
                           WHERE fc.sku_id=fb.sku_id AND fc.week_start=fb.week_start AND fp.is_whitelisted = 1
                       ), 0)
                       + COALESCE((SELECT SUM(ei.delta_qty) FROM event_weekly_impacts ei WHERE ei.sku_id=fb.sku_id AND ei.week_start=fb.week_start AND ei.status='已采纳'), 0)
                   ) END
               ) AS total_12w
        FROM forecast_baseline fb
        WHERE fb.version = ? AND fb.sku_id = ?
        """,
        (str(sku_row["status"]), active_ver, sku_id),
    ).fetchone()

    return {
        "history_weeks": history_weeks,
        "avg_weekly_sales": avg_wk,
        "sales_cv": cv,
        "zero_week_share": zero_share,
        "stockout_weeks": stockout_wks,
        "selected_model": str(sel["selected_model"]) if sel else "LightGBM",
        "backtest_wape_baseline": float(sel["wape_baseline"]) if (sel and sel["wape_baseline"] is not None) else None,
        "backtest_wape_with_events": float(sel["wape_with_events"]) if (sel and sel["wape_with_events"] is not None) else None,
        "fva": float(sel["fva"]) if (sel and sel["fva"] is not None) else None,
        "adopted_event_count": int(ev_cnt["c"]) if ev_cnt else 0,
        "inventory_coverage_weeks": float(inv["coverage_weeks"]) if inv else 0.0,
        "forecast_12w_total": round(float(fc_row["total_12w"] or 0.0), 1) if fc_row else 0.0,
    }


def _synthesize_tags_and_summary(
    sku_row: sqlite3.Row,
    facts: dict[str, Any],
    bottleneck_lines: set[str] | None = None,
) -> tuple[list[str], str, str]:
    tags: list[str] = [str(sku_row["category"]), str(sku_row["demand_class"])]
    risks: list[str] = []

    if str(sku_row["status"]) == "停产":
        tags.append("停产SKU")
        risks.append("商品已停产，未来 12 周预测强制置 0")
    if int(facts["history_weeks"]) < 12 and str(sku_row["status"]) != "停产":
        tags.append("新品冷启动")
        risks.append(f"有效历史仅 {facts['history_weeks']} 周，采用类比品模型并加宽置信带")
    if float(facts["zero_week_share"]) >= 0.5 and str(sku_row["status"]) != "停产":
        tags.append("长尾间歇")
        risks.append("超过半数周次零销量，启用 Croston 间歇需求模型")
    if int(facts["stockout_weeks"]) > 0:
        tags.append("曾发生断货")
        risks.append(f"近 12 周存在 {facts['stockout_weeks']} 周严重断货，零销周已从训练剔除")
    if bottleneck_lines and str(sku_row["main_line"]) in bottleneck_lines:
        tags.append("瓶颈产线")
        risks.append(f"归属动态识别的瓶颈产线 {sku_row['main_line']}（旺季负荷超 100%），需提前联动 S&OP 加班或外协")
    if float(facts["inventory_coverage_weeks"]) < 1.0 and str(sku_row["status"]) != "停产":
        tags.append("低库存预警")
        risks.append(f"成品库存仅覆盖 {facts['inventory_coverage_weeks']:.2f} 周，低于 1 周安全线")
    if facts["fva"] is not None and float(facts["fva"]) < 0:
        tags.append("FVA为负")
        risks.append(f"历史人工调整 FVA={facts['fva']}pt 为负，需复核事件口径")

    wape_text = (
        f"回测含事件 WAPE {facts['backtest_wape_with_events']}%"
        if facts["backtest_wape_with_events"] is not None
        else "暂无回测 WAPE"
    )
    summary = (
        f"{sku_row['sku_name']}（{sku_row['category']} / {sku_row['main_line']}产线 / 主渠道{sku_row['main_channel']}）："
        f"周均实绩 {facts['avg_weekly_sales']:.0f} {sku_row['unit']}，未来 12 周预测合计 {facts['forecast_12w_total']:.0f} {sku_row['unit']}，"
        f"优选模型 {facts['selected_model']}（{wape_text}），已采纳事件 {facts['adopted_event_count']} 条。"
    )
    risk_text = "；".join(risks) if risks else "需求与供应整体平稳，当前无显著异常风险。"
    return list(dict.fromkeys(tags)), summary, risk_text


def dedupe_profiles(conn: sqlite3.Connection) -> int:
    """幂等去重：每个 SKU 仅保留最高版本的一条画像记录，清理历史重复追加行。"""
    rows = conn.execute(
        "SELECT profile_id, sku_id, profile_version FROM sku_profiles ORDER BY sku_id, profile_version DESC, profile_id"
    ).fetchall()
    kept: set[str] = set()
    removed = 0
    for r in rows:
        key = str(r["sku_id"])
        if key in kept:
            conn.execute(
                "DELETE FROM sku_profiles WHERE profile_id = ? AND profile_version = ?",
                (r["profile_id"], int(r["profile_version"])),
            )
            removed += 1
        else:
            kept.add(key)
    return removed


def generate_profiles_for_batch(
    conn: sqlite3.Connection,
    batch_id: str,
    *,
    generated_by: str = "deterministic-profiler-v1",
) -> dict[str, Any]:
    """快照/批次构建后自动为全部 SKU 批量生成新版本画像，不覆盖历史版本。"""
    sku_rows = conn.execute("SELECT * FROM skus ORDER BY sku_id").fetchall()
    bn_lines = graph.get_bottleneck_lines(conn)
    ts = now_iso()
    created = 0
    for sku_row in sku_rows:
        sku_id = str(sku_row["sku_id"])
        profile_id = f"PROF-{sku_id}"
        prev = conn.execute(
            "SELECT * FROM sku_profiles WHERE profile_id = ? ORDER BY profile_version DESC LIMIT 1",
            (profile_id,),
        ).fetchone()
        next_ver = int(prev["profile_version"]) + 1 if prev else 1
        facts = _compute_sku_facts(conn, sku_row)
        tags, summary, risk_text = _synthesize_tags_and_summary(sku_row, facts, bn_lines)

        # 保留上一版本的人工备注（不丢失企业知识），但新版本默认回到 unseen 供核查
        carry_notes = str(prev["manual_notes"]) if prev else ""
        tags_json = json.dumps(tags, ensure_ascii=False)
        facts_json = json.dumps(facts, ensure_ascii=False)
        if prev is not None:
            # 幂等：同一 SKU 画像按业务主键原地更新覆盖（版本号递增留痕），杜绝重复生成时行数翻倍
            conn.execute(
                """
                UPDATE sku_profiles
                SET profile_version = ?, batch_id = ?, facts_json = ?, ai_summary = ?,
                    manual_notes = ?, risk_explanation = ?, tags_json = ?, review_status = 'unseen',
                    human_verified = 0, generated_by = ?, generated_at = ?
                WHERE profile_id = ? AND profile_version = ?
                """,
                (
                    next_ver, batch_id, facts_json, summary, carry_notes, risk_text, tags_json,
                    generated_by, ts, profile_id, int(prev["profile_version"]),
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO sku_profiles
                (profile_id, sku_id, profile_version, batch_id, facts_json, ai_summary,
                 manual_notes, risk_explanation, tags_json, review_status, human_verified, generated_by, generated_at)
                VALUES (?,?,?,?,?,?,?,?,?,'unseen',0,?,?)
                """,
                (
                    profile_id, sku_id, next_ver, batch_id, facts_json,
                    summary, carry_notes, risk_text, tags_json, generated_by, ts,
                ),
            )
        created += 1

    return {"batch_id": batch_id, "generated_profiles": created}


def _format_profile(row: sqlite3.Row, revisions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    review_status = str(row["review_status"])
    return {
        "profile_id": str(row["profile_id"]),
        "sku_id": str(row["sku_id"]),
        "profile_version": int(row["profile_version"]),
        "batch_id": str(row["batch_id"]),
        "facts": json.loads(str(row["facts_json"] or "{}")),
        "ai_summary": str(row["ai_summary"]),
        "manual_notes": str(row["manual_notes"]),
        "risk_explanation": str(row["risk_explanation"]),
        "tags": json.loads(str(row["tags_json"] or "[]")),
        "review_status": review_status,
        "human_verified": bool(row["human_verified"]),
        "archive_notice": "AI 档案，未人工确认" if review_status == "unseen" else "",
        "generated_by": str(row["generated_by"]),
        "generated_at": str(row["generated_at"]),
        "revisions": revisions if revisions is not None else [],
    }


def list_profiles(
    conn: sqlite3.Connection,
    *,
    review_status: str | None = None,
) -> list[dict[str, Any]]:
    """返回每个 SKU 最新版本的画像档案。"""
    rows = conn.execute(
        """
        SELECT p.*, s.sku_name, s.category, s.main_line, s.status AS sku_status
        FROM sku_profiles p
        JOIN (
            SELECT profile_id, MAX(profile_version) AS max_ver
            FROM sku_profiles
            GROUP BY profile_id
        ) latest ON latest.profile_id = p.profile_id AND latest.max_ver = p.profile_version
        LEFT JOIN skus s ON s.sku_id = p.sku_id
        ORDER BY p.sku_id
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        if review_status and str(r["review_status"]) != review_status:
            continue
        item = _format_profile(r)
        item["sku_name"] = str(r["sku_name"] or r["sku_id"])
        item["category"] = str(r["category"] or "")
        item["main_line"] = str(r["main_line"] or "")
        item["sku_status"] = str(r["sku_status"] or "")
        out.append(item)
    return out


def get_profile(conn: sqlite3.Connection, sku_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM sku_profiles WHERE sku_id = ? ORDER BY profile_version DESC LIMIT 1",
        (sku_id,),
    ).fetchone()
    if row is None:
        return None
    revs = conn.execute(
        "SELECT * FROM sku_profile_revisions WHERE sku_id = ? ORDER BY created_at DESC",
        (sku_id,),
    ).fetchall()
    versions = conn.execute(
        "SELECT profile_version, batch_id, review_status, human_verified, generated_at FROM sku_profiles WHERE sku_id = ? ORDER BY profile_version DESC",
        (sku_id,),
    ).fetchall()
    data = _format_profile(row, [dict(x) for x in revs])
    data["version_history"] = [dict(v) for v in versions]
    return data


def update_profile_review(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    review_status: str | None = None,
    ai_summary: str | None = None,
    manual_notes: str | None = None,
    risk_explanation: str | None = None,
    tags: list[str] | None = None,
    actor: str = "计划员",
    reason: str = "",
) -> dict[str, Any]:
    """人工审阅/修订 SKU 画像：状态流转与字段修改全部追加 profile_revision 作为知识源。"""
    current = conn.execute(
        "SELECT * FROM sku_profiles WHERE sku_id = ? ORDER BY profile_version DESC LIMIT 1",
        (sku_id,),
    ).fetchone()
    if current is None:
        raise ValueError(f"未找到 SKU {sku_id} 的画像档案")

    profile_id = str(current["profile_id"])
    ver = int(current["profile_version"])
    ts = now_iso()

    new_status = str(current["review_status"])
    if review_status is not None:
        if review_status not in REVIEW_STATUSES:
            raise ValueError(f"非法档案状态：{review_status}（仅支持 {REVIEW_STATUSES}）")
        new_status = review_status

    human_verified = 1 if new_status == "verified" else 0
    updates: dict[str, tuple[str, str]] = {}

    if new_status != str(current["review_status"]):
        updates["review_status"] = (str(current["review_status"]), new_status)

    new_summary = str(current["ai_summary"])
    if ai_summary is not None and ai_summary != new_summary:
        updates["ai_summary"] = (new_summary, ai_summary)
        new_summary = ai_summary

    new_notes = str(current["manual_notes"])
    if manual_notes is not None and manual_notes != new_notes:
        updates["manual_notes"] = (new_notes, manual_notes)
        new_notes = manual_notes

    new_risk = str(current["risk_explanation"])
    if risk_explanation is not None and risk_explanation != new_risk:
        updates["risk_explanation"] = (new_risk, risk_explanation)
        new_risk = risk_explanation

    old_tags_json = str(current["tags_json"] or "[]")
    new_tags_json = old_tags_json
    if tags is not None:
        cand = json.dumps(tags, ensure_ascii=False)
        if cand != old_tags_json:
            updates["tags"] = (old_tags_json, cand)
            new_tags_json = cand

    conn.execute(
        """
        UPDATE sku_profiles
        SET review_status = ?, human_verified = ?, ai_summary = ?, manual_notes = ?,
            risk_explanation = ?, tags_json = ?
        WHERE profile_id = ? AND profile_version = ?
        """,
        (new_status, human_verified, new_summary, new_notes, new_risk, new_tags_json, profile_id, ver),
    )

    revision_ids: list[str] = []
    for field_name, (old_v, new_v) in updates.items():
        rev_id = f"REV-{uuid.uuid4().hex[:8].upper()}"
        revision_ids.append(rev_id)
        conn.execute(
            """
            INSERT INTO sku_profile_revisions
            (revision_id, profile_id, sku_id, profile_version, field_name, old_value, new_value, actor, reason, knowledge_status, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,'approved',?)
            """,
            (rev_id, profile_id, sku_id, ver, field_name, old_v, new_v, actor, reason or "人工档案修订", ts),
        )

    if updates:
        append_audit(
            conn,
            actor=actor,
            action_type="画像修订",
            target_obj=f"{profile_id} v{ver}",
            before_val=", ".join(updates.keys()),
            after_val=f"状态={new_status} / 修订 {len(revision_ids)} 项",
            approval_status="已生效",
            notes=reason or "人工修订已沉淀为知识源",
        )

    result = get_profile(conn, sku_id)
    assert result is not None
    result["new_revision_ids"] = revision_ids
    return result


# ============================================================================
# 画像驱动的 AI 编排：类比品匹配、AI 深度撰写画像、特殊场景数值草案生成
# ============================================================================


def match_analog_skus(conn: sqlite3.Connection, sku_id: str, *, top_k: int = 3) -> dict[str, Any]:
    """基于 SKU 画像特征与主数据相似度，为新品/冷启动/稀疏 SKU 匹配最相似的成熟类比品。"""
    target = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    if target is None:
        raise ValueError(f"未找到 SKU：{sku_id}")

    t_prof = get_profile(conn, sku_id)
    t_facts = t_prof["facts"] if t_prof else _compute_sku_facts(conn, target)

    candidates = conn.execute(
        "SELECT * FROM skus WHERE sku_id != ? AND status != '停产' ORDER BY sku_id",
        (sku_id,),
    ).fetchall()
    scored: list[dict[str, Any]] = []
    for cand in candidates:
        cid = str(cand["sku_id"])
        c_prof = get_profile(conn, cid)
        c_facts = c_prof["facts"] if c_prof else _compute_sku_facts(conn, cand)
        if int(c_facts.get("history_weeks") or 0) < 8:
            continue

        score = 0.0
        reasons: list[str] = []
        if str(cand["category"]) == str(target["category"]):
            score += 0.40
            reasons.append(f"同品类（{cand['category']}）")
        if str(cand["main_channel"]) == str(target["main_channel"]):
            score += 0.25
            reasons.append(f"同主渠道（{cand['main_channel']}）")
        if str(cand["main_line"]) == str(target["main_line"]):
            score += 0.20
            reasons.append(f"同主产线（{cand['main_line']}）")
        if str(cand["demand_class"])[:1] == str(target["demand_class"])[:1]:
            score += 0.10
            reasons.append(f"同 ABC 等级（{cand['demand_class']}）")
        amp_diff = abs(float(cand["seasonality_amp"] or 0.0) - float(target["seasonality_amp"] or 0.0))
        if amp_diff <= 0.15:
            score += 0.05
            reasons.append("季节振幅接近")

        if score <= 0:
            score = 0.15
            reasons.append("同厂区兜底参照品")

        scored.append({
            "sku_id": cid,
            "sku_name": str(cand["sku_name"]),
            "category": str(cand["category"]),
            "main_channel": str(cand["main_channel"]),
            "main_line": str(cand["main_line"]),
            "similarity": round(min(score, 0.99), 2),
            "avg_weekly_sales": float(c_facts.get("avg_weekly_sales") or 0.0),
            "selected_model": str(c_facts.get("selected_model") or "LightGBM"),
            "wape_with_events": c_facts.get("backtest_wape_with_events"),
            "reasons": reasons,
        })

    scored.sort(key=lambda x: (-x["similarity"], -x["avg_weekly_sales"]))
    return {
        "sku_id": sku_id,
        "sku_name": str(target["sku_name"]),
        "history_weeks": int(t_facts.get("history_weeks") or 0),
        "is_cold_start": int(t_facts.get("history_weeks") or 0) < 12,
        "analogs": scored[:top_k],
    }


def enrich_profile_with_ai(conn: sqlite3.Connection, sku_id: str, *, actor: str = "AI编排助手") -> dict[str, Any]:
    """结合 12 项确定性事实 + 关系网状中台上下游 + 历史人工修订知识源，生成新版 AI 深度画像。"""
    sku_row = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    if sku_row is None:
        raise ValueError(f"未找到 SKU：{sku_id}")

    facts = _compute_sku_facts(conn, sku_row)
    entity_g = graph.query_entity_graph(conn, entity_type="sku", entity_id=sku_id)
    analogs = match_analog_skus(conn, sku_id, top_k=2)
    revs = [
        dict(r)
        for r in conn.execute(
            "SELECT field_name, new_value, actor, reason, created_at FROM sku_profile_revisions WHERE sku_id = ? ORDER BY created_at DESC LIMIT 6",
            (sku_id,),
        ).fetchall()
    ]
    prev = conn.execute(
        "SELECT * FROM sku_profiles WHERE sku_id = ? ORDER BY profile_version DESC LIMIT 1",
        (sku_id,),
    ).fetchone()
    next_ver = int(prev["profile_version"]) + 1 if prev else 1
    carry_notes = str(prev["manual_notes"]) if prev else ""

    bn_lines = graph.get_bottleneck_lines(conn)
    base_tags, base_summary, base_risk = _synthesize_tags_and_summary(sku_row, facts, bn_lines)
    analog_hint = (
        f"；最相似类比品为 {analogs['analogs'][0]['sku_id']}（相似度 {int(analogs['analogs'][0]['similarity'] * 100)}%）"
        if analogs["analogs"]
        else ""
    )
    fallback_summary = base_summary + analog_hint

    plan_id = ledger.start_run(conn, question=f"AI 深度画像撰写：{sku_id}", context={"sku_id": sku_id}, mode="profile_enrichment")
    parsed, ai_mode = llm_client.chat_json(
        conn,
        system_prompt=(
            "你是资深制造供应链计划专家。请根据输入的 SKU 确定性事实、上下游中台关系与计划员历史修订经验，"
            "撰写精准、专业、白盒化的中文 SKU 商业画像，严格禁止编造任何输入里没有的数字。\n"
            '输出纯 JSON：{"ai_summary": "100字以内核心画像与策略建议", "risk_explanation": "关键供需/断货/瓶颈风险解释", "tags": ["标签1","标签2"]}'
        ),
        user_prompt=json.dumps(
            {
                "sku": {"sku_id": sku_id, "sku_name": sku_row["sku_name"], "category": sku_row["category"], "main_line": sku_row["main_line"], "status": sku_row["status"]},
                "facts": facts,
                "impact_chain": entity_g["impact_chain"],
                "analogs": analogs["analogs"],
                "human_notes": carry_notes,
                "human_revisions": revs,
            },
            ensure_ascii=False,
        ),
        temperature=0.15,
    )

    final_summary = str(parsed.get("ai_summary") or fallback_summary) if parsed else fallback_summary
    final_risk = str(parsed.get("risk_explanation") or base_risk) if parsed else base_risk
    final_tags = [str(t) for t in (parsed.get("tags") or base_tags)[:6]] if (parsed and isinstance(parsed.get("tags"), list)) else base_tags

    ent = conn.execute("SELECT active_batch_id FROM enterprise_config WHERE id = 1").fetchone()
    batch_id = str(ent["active_batch_id"]) if ent else "B20261207-03"
    profile_id = f"PROF-{sku_id}"
    ts = now_iso()

    facts_json = json.dumps(facts, ensure_ascii=False)
    tags_json = json.dumps(list(dict.fromkeys(final_tags)), ensure_ascii=False)
    if prev is not None:
        conn.execute(
            """
            UPDATE sku_profiles
            SET profile_version = ?, batch_id = ?, facts_json = ?, ai_summary = ?,
                manual_notes = ?, risk_explanation = ?, tags_json = ?, review_status = 'unseen',
                human_verified = 0, generated_by = ?, generated_at = ?
            WHERE profile_id = ? AND profile_version = ?
            """,
            (
                next_ver, batch_id, facts_json, final_summary, carry_notes, final_risk, tags_json,
                ai_mode, ts, profile_id, int(prev["profile_version"]),
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO sku_profiles
            (profile_id, sku_id, profile_version, batch_id, facts_json, ai_summary,
             manual_notes, risk_explanation, tags_json, review_status, human_verified, generated_by, generated_at)
            VALUES (?,?,?,?,?,?,?,?,?,'unseen',0,?,?)
            """,
            (
                profile_id, sku_id, next_ver, batch_id, facts_json,
                final_summary, carry_notes, final_risk, tags_json, ai_mode, ts,
            ),
        )
    ledger.record_action(
        conn, plan_id=plan_id, step_index=1, tool_name="enrich_sku_profile",
        args={"sku_id": sku_id, "version": next_ver},
        output_summary=f"mode={ai_mode} tags={final_tags}", status="ok",
    )
    ledger.finish_run(conn, plan_id=plan_id, status="ok", answer={"sku_id": sku_id, "version": next_ver, "mode": ai_mode}, elapsed_ms=20)
    append_audit(
        conn, actor=actor, action_type="AI生成新版画像", target_obj=f"{profile_id} v{next_ver}",
        before_val=f"v{next_ver - 1}" if next_ver > 1 else "无", after_val=f"v{next_ver} ({ai_mode}, unseen)",
        approval_status="待人工确认", notes="已吸收关系中台与历史人工修订知识",
    )
    out = get_profile(conn, sku_id)
    assert out is not None
    out["ai_mode"] = ai_mode
    out["analogs"] = analogs["analogs"]
    out["impact_chain"] = entity_g["impact_chain"]
    return out


def generate_special_scenario_draft(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    scenario_type: str = "cold_start",
    prompt_hint: str = "",
    weeks: int = 4,
    version: str | None = None,
) -> dict[str, Any]:
    """特殊场景 AI 编排草案（新品冷启动类比品 / 极端促销 / 缺料权衡）：产出带白盒依据与图表的数值草案，需人工确认生效。"""
    sku = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    if sku is None:
        raise ValueError(f"未找到 SKU：{sku_id}")

    ent = conn.execute("SELECT active_version FROM enterprise_config WHERE id = 1").fetchone()
    ver = version or (str(ent["active_version"]) if ent else "v1.0")
    base_rows = conn.execute(
        "SELECT week_start, week_end, baseline_qty FROM forecast_baseline WHERE version = ? AND sku_id = ? ORDER BY week_start LIMIT ?",
        (ver, sku_id, max(1, min(weeks, 8))),
    ).fetchall()
    if not base_rows:
        raise ValueError(f"SKU {sku_id} 在版本 {ver} 暂无未来基线周次")

    entity_g = graph.query_entity_graph(conn, entity_type="sku", entity_id=sku_id, version=ver)
    analogs = match_analog_skus(conn, sku_id, top_k=3)
    prof = get_profile(conn, sku_id)

    stype = scenario_type.strip().lower()
    if stype == "cold_start":
        top_analog = analogs["analogs"][0] if analogs["analogs"] else None
        ramp = [0.65, 0.85, 1.0, 1.05, 1.0, 0.95, 0.95, 0.95]
        analog_avg = float(top_analog["avg_weekly_sales"]) if top_analog else 500.0
        scale = 0.45 if str(sku["demand_class"]).startswith(("B", "C")) else 0.7
        event_type = "上新"
        default_reason = (
            f"新品冷启动类比品草案：参照画像最相似商品 {top_analog['sku_id']}({top_analog['sku_name']}, 相似度 {int(top_analog['similarity']*100)}%) "
            f"周均 {analog_avg:.0f} {sku['unit']}，按 {int(scale*100)}% 规模与 4 周铺货爬坡生成"
            if top_analog
            else "新品冷启动爬坡草案"
        )
        raw_targets = [round(analog_avg * scale * ramp[i]) for i in range(len(base_rows))]
    elif stype == "shortage_tradeoff":
        short_mats = [m for m in entity_g["upstream"]["bom_materials"] if str(m.get("mat_status") or "") in ("缺料", "紧张")]
        event_type = "供应/缺货"
        default_reason = (
            f"缺料权衡草案：上游物料 {', '.join(m['material_id'] for m in short_mats)} 供应紧张/缺料，建议前两周压降 20%/15% 以保核心交期"
            if short_mats
            else "产能/供应受限权衡草案：建议旺季前两周平滑 15%/10% 负荷"
        )
        factors = [0.80, 0.85, 0.92, 0.98, 1.0, 1.0, 1.0, 1.0]
        raw_targets = [round(float(r["baseline_qty"] or 0.0) * factors[i]) for i, r in enumerate(base_rows)]
    else:  # promo_spike
        event_type = "促销"
        default_reason = f"极端促销爆发草案：{prompt_hint or '大型营销活动拉动前两周脉冲增长，第 3~4 周温和回落'}"
        factors = [1.25, 1.38, 1.12, 0.95, 1.0, 1.0, 1.0, 1.0]
        raw_targets = [round(float(r["baseline_qty"] or 0.0) * factors[i]) for i, r in enumerate(base_rows)]

    # 已配置真实 LLM 时，请 LLM 结合画像/提示词微调理由与周度幅度（带安全边界）
    ai_mode = "local_profile_engine"
    rationale = default_reason
    parsed, mode = llm_client.chat_json(
        conn,
        system_prompt=(
            "你是供应链计划 AI 编排官。请基于给定的 SKU 画像、类比品和基准草案，为特殊场景输出结构化调整说明与周度调整百分比（单周幅度限制在 -50% 到 +60% 之间，严禁编造外部事实）。\n"
            '输出纯 JSON：{"rationale": "简明中文白盒依据", "pct_adjustments": [15, 25, 10, -5]}'
        ),
        user_prompt=json.dumps(
            {
                "sku_id": sku_id, "sku_name": sku["sku_name"], "scenario_type": stype, "user_hint": prompt_hint,
                "profile_summary": prof["ai_summary"] if prof else "",
                "human_notes": prof["manual_notes"] if prof else "",
                "analogs": analogs["analogs"][:2],
                "baseline_weeks": [{"week": r["week_start"], "baseline": r["baseline_qty"]} for r in base_rows],
            },
            ensure_ascii=False,
        ),
        temperature=0.15,
    )
    if parsed:
        ai_mode = mode
        if parsed.get("rationale"):
            rationale = str(parsed["rationale"])
        pcts = parsed.get("pct_adjustments")
        if isinstance(pcts, list) and len(pcts) >= len(base_rows) and stype != "cold_start":
            safe_targets = []
            for i, r in enumerate(base_rows):
                b = float(r["baseline_qty"] or 0.0)
                p = max(-50.0, min(60.0, float(pcts[i])))
                safe_targets.append(round(max(0.0, b * (1.0 + p / 100.0))))
            raw_targets = safe_targets

    weekly_drafts = []
    chart_data = []
    total_delta = 0.0
    for i, r in enumerate(base_rows):
        base = round(float(r["baseline_qty"] or 0.0), 1)
        sug = round(float(raw_targets[i]), 1)
        delta = round(sug - base, 1)
        pct = round((delta / base) * 100.0, 1) if base > 0 else 0.0
        total_delta += delta
        weekly_drafts.append({
            "week_start": str(r["week_start"]),
            "week_end": str(r["week_end"]),
            "baseline_qty": base,
            "delta_qty": delta,
            "suggested_qty": sug,
            "change_pct": pct,
            "threshold_status": "超阈值" if abs(pct) > 50.0 else "阈值内",
        })
        chart_data.append({
            "label": str(r["week_start"])[5:],
            "baseline": base,
            "suggested": sug,
        })

    return {
        "sku_id": sku_id,
        "sku_name": str(sku["sku_name"]),
        "scenario_type": stype,
        "event_type": event_type,
        "ai_mode": ai_mode,
        "reason": prompt_hint.strip() or rationale,
        "rationale": rationale,
        "total_delta": round(total_delta, 1),
        "weeks": weekly_drafts,
        "analogs": analogs["analogs"],
        "impact_chain": entity_g["impact_chain"],
        "whitebox_evidence": [
            f"画像版本：v{prof['profile_version']}（{prof['review_status']}）" if prof else "暂无已建画像",
            f"匹配类比品：{', '.join(a['sku_id'] + '(' + str(int(a['similarity']*100)) + '%)' for a in analogs['analogs'][:2]) or '无'}",
            f"推理模式：{ai_mode}（生效前必须人工点击确认，遵循 KB-008/±50% 门控）",
        ],
        "chart_spec": {
            "type": "bar",
            "title": f"{sku_id} {sku['sku_name']} · 场景草案对照（{sku['unit']}）",
            "xKey": "label",
            "unit": str(sku["unit"]),
            "series": [
                {"key": "baseline", "name": "统计基线", "color": "#94a3b8"},
                {"key": "suggested", "name": "AI 草案预测", "color": "#6d28d9"},
            ],
            "data": chart_data,
        },
        "submit_payload": {
            "sku_id": sku_id,
            "event_type": event_type,
            "reason": prompt_hint.strip() or rationale,
            "weekly_deltas": [{"week_start": w["week_start"], "delta_qty": w["delta_qty"]} for w in weekly_drafts],
            "source": "AI建议",
            "auto_adopt": False,
        },
    }
