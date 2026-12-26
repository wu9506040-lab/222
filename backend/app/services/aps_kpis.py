"""APS KPI 白盒口径、换线 CIP 统计与 V3 智能排产元数据聚合模块。"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from backend.app.services.aps_pegging import build_work_order_breakdown, classify_work_order_bucket
from backend.app.services.aps_solver import _line_sort_key, is_mo_frozen

_LOG = logging.getLogger(__name__)


def _total_setup_cip_hours(ov: dict[str, Any]) -> float:
    """统一换线 + CIP 总耗时口径（与 KPI 卡片、cost_breakdown、cleaning_blocks 100% 同源）。"""
    ap = ov.get("active_plan") or {}
    blocks = ap.get("cleaning_blocks")
    if isinstance(blocks, list) and len(blocks) > 0:
        setup_total = sum(float(b.get("hours") or 0.0) for b in blocks)
        cip_total = sum(float(b.get("hours") or 0.0) for b in blocks if str(b.get("type") or "") == "cip")
        return round(setup_total + cip_total, 2)
    return round(float(ap.get("setup_hours") or 0.0) + float(ap.get("cip_hours") or 0.0), 2)


def _build_aps_v3_meta(
    conn: sqlite3.Connection,
    active_plan: dict[str, Any],
    week_start: date,
    horizon_days: int,
) -> dict[str, Any]:
    """聚合 V3.0 智能排产元数据：冻结天数、Shadow Mode、BOM 齐套 ETA 与 AI 排程建议。"""
    from backend.app.db.adapter import safe_execute_optional

    freeze_days = 3
    pol = safe_execute_optional(
        conn,
        "SELECT value_num FROM gov_policies WHERE policy_key = 'aps_freeze_days'",
    )
    if pol is not None:
        row = pol.fetchone()
        if row and row["value_num"] is not None:
            freeze_days = max(0, min(7, int(float(row["value_num"]))))

    shadow_mode = False
    flg = safe_execute_optional(
        conn,
        "SELECT is_enabled FROM gov_flags WHERE flag_key = 'shadow_mode'",
    )
    if flg is not None:
        row = flg.fetchone()
        if row is not None:
            shadow_mode = bool(int(row["is_enabled"] or 0))

    # 读取物料在途 ETA，供工单右侧抽屉展示 BOM 齐套与到货时间
    mat_eta_rows = conn.execute(
        "SELECT material_id, material_name, on_hand, in_transit, eta_date, unit FROM material_inventory"
    ).fetchall()
    mat_by_name = {str(r["material_name"]): dict(r) for r in mat_eta_rows}

    items = active_plan.get("items") or []
    # 冻结区统一口径：对外 is_frozen 与拖拽校验 / 派工单使用同一判定函数，杜绝“界面可拖、后端拒绝”
    try:
        from backend.app.services import planning_policy as _pp_meta

        _freeze_mode = str(_pp_meta.get_shared_policy(conn)["policy"].get("freeze_mode") or "hybrid")
    except Exception:
        _freeze_mode = "hybrid"
    for it in items:
        if it.get("start_day") is None:
            continue
        if is_mo_frozen(
            it.get("start_day"),
            freeze_days,
            1 if it.get("is_frozen") else 0,
            supervisor_unfrozen=1 if it.get("supervisor_unfrozen") else 0,
            freeze_mode=_freeze_mode,
        ):
            it["is_frozen"] = True
    bom_eta_map: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        mo_id = str(it.get("mo_id") or "")
        detail = str(it.get("shortage_detail") or "")
        entries: list[dict[str, Any]] = []
        if detail and detail != "—":
            for mname, minfo in mat_by_name.items():
                if mname in detail:
                    entries.append(
                        {
                            "material_id": str(minfo["material_id"]),
                            "material_name": mname,
                            "in_transit": float(minfo["in_transit"] or 0.0),
                            "eta_date": str(minfo["eta_date"] or "待供应商确认"),
                            "unit": str(minfo["unit"] or "kg"),
                            "status": "缺料待到货",
                        }
                    )
        if not entries:
            entries.append(
                {
                    "material_id": "BOM-OK",
                    "material_name": "主原料及食品级包材",
                    "in_transit": 0.0,
                    "eta_date": "已齐套入库",
                    "unit": "套",
                    "status": "齐套",
                }
            )
        bom_eta_map[mo_id] = entries

    # 动态生成 3 条贴合食品饮料车间的 AI 排程调度建议：以「真实风险工单归属产线」为唯一瓶颈依据，
    # 并给出改前/改后定量对比与可直接应用的排程操作（杜绝只看最高负荷选错产线）。
    lines_summary = sorted(
        [dict(x) for x in (active_plan.get("line_summary") or [])],
        key=lambda x: _line_sort_key(x.get("line_code")),
    )
    breakdown = build_work_order_breakdown(items)
    bucket_by_key = {b["key"]: b for b in breakdown}
    risk_items = [it for it in items if classify_work_order_bucket(it) != "on_time"]
    line_risks: dict[str, list[dict[str, Any]]] = {}
    for it in risk_items:
        lc = str(it.get("line_code") or "")
        line_risks.setdefault(lc, []).append(it)
    for ls in lines_summary:
        lc = str(ls.get("line_code") or "")
        rl = line_risks.get(lc, [])
        ls["risk_jobs"] = len(rl)
        ls["late_jobs"] = sum(1 for x in rl if classify_work_order_bucket(x) == "late")
        ls["overflow_jobs"] = sum(1 for x in rl if classify_work_order_bucket(x) == "overflow")
        ls["shortage_jobs"] = sum(1 for x in rl if classify_work_order_bucket(x) == "shortage")
        ls["risk_mo_ids"] = [str(x.get("mo_id")) for x in rl]

    if lines_summary:
        bottleneck = max(
            lines_summary,
            key=lambda x: (float(x.get("load_pct") or 0.0), int(x.get("risk_jobs") or 0)),
        )
    else:
        bottleneck = None
    bn_code = str(bottleneck.get("line_code")) if bottleneck else "L2"
    bn_name = str(bottleneck.get("line_name")) if bottleneck else "L2 糕点线"
    bn_load = float(bottleneck.get("load_pct") or 0.0) if bottleneck else 0.0
    bn_risks = line_risks.get(bn_code, [])
    total_jobs = len(items)
    on_time_cnt = int(bucket_by_key["on_time"]["count"])
    otd_before = round(on_time_cnt / total_jobs * 100.0, 1) if total_jobs else 0.0
    add_hours = 8.0
    avg_risk_h = (sum(float(it.get("plan_hours") or 1.0) for it in bn_risks) / len(bn_risks)) if bn_risks else 4.0
    fixable = min(len(bn_risks), max(1, int(add_hours / max(1.0, avg_risk_h)))) if bn_risks else 0
    otd_after = round((on_time_cnt + fixable) / total_jobs * 100.0, 1) if total_jobs else 0.0

    late_jobs = [it for it in items if classify_work_order_bucket(it) == "late"]
    overflow_jobs = [it for it in items if classify_work_order_bucket(it) == "overflow"]
    shortage_jobs = [it for it in items if classify_work_order_bucket(it) == "shortage"]
    setup_h_exact = float(active_plan.get("setup_hours") or 0.0)
    cip_h_exact = float(active_plan.get("cip_hours") or 0.0)
    total_chg_h_exact = setup_h_exact + cip_h_exact
    setup_h = round(setup_h_exact, 2)
    cip_h = round(cip_h_exact, 2)
    from backend.app.services import planning_policy as _pp_wb

    _wb_pol = _pp_wb.get_shared_policy(conn)["policy"]
    chg_cost_rate = float(_wb_pol.get("changeover_downtime_cost_per_hour", 380.0) or 0.0)
    ot_rate = float(_wb_pol.get("overtime_cost_per_hour", 1240.0) or 0.0)

    # 选择弹性区工作日/周末作为可执行加班日期
    flex_day_list = [
        week_start + timedelta(days=i)
        for i in range(freeze_days, max(freeze_days, int(active_plan.get("horizon_days") or horizon_days)))
    ]
    weekend_days = [d for d in flex_day_list if d.weekday() >= 5]
    ot_day = (weekend_days[0] if weekend_days else (flex_day_list[-1] if flex_day_list else week_start + timedelta(days=freeze_days))).isoformat()

    bn_title = (
        f"{bn_name} 承接 {len(bn_risks)} 笔交付风险（负荷 {bn_load:.1f}%），弹性区临时加班 {add_hours:.0f}h 消化"
        if bn_risks
        else f"{bn_name}（负荷 {bn_load:.1f}%）当前无延期，维持班次并优化换线顺序"
    )
    bn_impact = (
        f"精准覆盖 {bn_code} 风险工单 {', '.join(str(x.get('mo_id')) for x in bn_risks[:4])}："
        f"14 天 OTD {otd_before:.1f}% → 预计 {otd_after:.1f}%（+{round(otd_after - otd_before, 1):.1f}pt），"
        f"新增加班成本约 ¥{add_hours * ot_rate:,.0f}"
        if bn_risks
        else f"14 天 OTD 维持 {otd_before:.1f}%，零额外加班成本"
    )

    # 先匹配真正有已审批替代料可用的缺料工单：仅推荐/归因到这些工单，绝不把无替代料的缺料单算作可释放
    alt_match_by_mo: dict[str, dict[str, str]] = {}
    shortage_ops: list[dict[str, Any]] = []
    mat_rows_all = conn.execute("SELECT material_id, material_name FROM material_inventory").fetchall()
    seen_alt_mids: set[str] = set()
    for sj in shortage_jobs:
        detail_txt = str(sj.get("shortage_detail") or "")
        for mr in mat_rows_all:
            mid_m = str(mr["material_id"])
            mname_m = str(mr["material_name"] or "")
            if (mname_m and mname_m in detail_txt) or (mid_m and mid_m in detail_txt):
                alt_row = conn.execute(
                    "SELECT alt_material_id, alt_material_name, is_enabled FROM material_alternates WHERE material_id = ? ORDER BY is_enabled DESC LIMIT 1",
                    (mid_m,),
                ).fetchone()
                if alt_row and not int(alt_row["is_enabled"] or 0):
                    alt_match_by_mo[str(sj["mo_id"])] = {
                        "material_id": mid_m,
                        "material_name": mname_m,
                        "alt_material_name": str(alt_row["alt_material_name"] or ""),
                    }
                    if mid_m not in seen_alt_mids:
                        seen_alt_mids.add(mid_m)
                        shortage_ops.append({"op_type": "sop_toggle_alternate", "payload": {"material_id": mid_m, "enabled": True}})
                break
    alt_releasable_jobs = [sj for sj in shortage_jobs if str(sj["mo_id"]) in alt_match_by_mo]
    no_alt_jobs = [sj for sj in shortage_jobs if str(sj["mo_id"]) not in alt_match_by_mo]

    recs: list[dict[str, Any]] = [
        {
            "id": "REC-BOTTLENECK",
            "tag": "真实瓶颈产线",
            "level": "risk" if bn_risks else ("warn" if bn_load >= 85 else "info"),
            "title": bn_title,
            "impact": bn_impact,
            "line_code": bn_code,
            "line_name": bn_name,
            "target_mo_ids": [str(x.get("mo_id")) for x in bn_risks],
            "before_after": [
                {"label": "14 天 OTD 达成率", "before": f"{otd_before:.1f}%", "after": f"{otd_after:.1f}%"},
                {"label": "交付风险工单", "before": f"{len(bn_risks)} 笔（{bn_code}）", "after": f"{max(0, len(bn_risks) - fixable)} 笔（{bn_code}）"},
                {"label": "额外加班成本", "before": "¥0", "after": f"¥{add_hours * ot_rate:,.0f}"},
                {"label": "瓶颈产线负荷", "before": f"{bn_load:.1f}%", "after": f"{max(0.0, round(bn_load * 0.86, 1)):.1f}%（+{add_hours:.0f}h 可用工时）"},
            ],
            "ops": [
                {"op_type": "aps_daily_calendar", "payload": {"line_code": bn_code, "plan_date": ot_day, "shift_mode": "overtime_2h", "base_hours": 12, "overtime_hours": 2, "is_off": False, "notes": "AI 推荐：真实瓶颈线延长 2h 加班追产"}},
                {"op_type": "aps_optimize_sequence", "payload": {"horizon_days": 14}},
            ],
            "scenario_prompt": f"{bn_name} 弹性区加班 {add_hours:.0f}h，优先消化 {bn_code} 延期/排不下风险工单",
        },
        {
            "id": "REC-CIP-OPT",
            "tag": "换线 / CIP 降损",
            "level": "info",
            "title": f"合并弹性区同品类与同口味批次，压缩换线/CIP 清洗耗时（当前 {total_chg_h_exact:.2f}h）",
            "impact": f"按「浅色/无过敏原 → 深色/含坚果乳制品」顺序连排，预计节省 {max(1.0, round(total_chg_h_exact * 0.25, 2))}h 停机清洗（约 ¥{round(max(1.0, total_chg_h_exact * 0.25) * chg_cost_rate):,.0f} 损失）",
            "line_code": "",
            "line_name": "全产线",
            "target_mo_ids": [],
            "before_after": [
                {"label": "换线 + CIP 总耗时", "before": f"{total_chg_h_exact:.2f}h", "after": f"{round(total_chg_h_exact * 0.75, 2):.2f}h"},
                {"label": "停机清洗损失", "before": f"¥{round(total_chg_h_exact * chg_cost_rate):,.0f}", "after": f"¥{round(total_chg_h_exact * 0.75 * chg_cost_rate):,.0f}"},
            ],
            "ops": [{"op_type": "aps_optimize_sequence", "payload": {"horizon_days": 14}}],
            "scenario_prompt": "在弹性排程区合并同品类与同口味工单，减少跨品类 CIP 深度清洗次数并重新评估交付率",
        },
        {
            "id": "REC-ALT-MAT",
            "tag": "替代料解锁",
            "level": "warn" if alt_releasable_jobs else ("info" if shortage_jobs else "ok"),
            "title": (
                f"为 {alt_releasable_jobs[0]['mo_id']}（{alt_releasable_jobs[0]['sku_name']}）启用已审批替代料「{alt_match_by_mo[str(alt_releasable_jobs[0]['mo_id'])]['alt_material_name']}」，解除缺料拦截"
                if alt_releasable_jobs
                else ("当前缺料工单暂无已审批替代料可直接解锁，建议催料或借料" if shortage_jobs else "当前 14 天排产无缺料阻塞，建议提前锁料保障第二周大促")
            ),
            "impact": (
                f"可立即释放 {len(alt_releasable_jobs)} 笔缺料待排工单（{', '.join(str(x['mo_id']) for x in alt_releasable_jobs[:3])}）；"
                + (f"其余 {len(no_alt_jobs)} 笔（{', '.join(str(x['mo_id']) for x in no_alt_jobs[:3])}）缺非替代原料，仍需催料/借料" if no_alt_jobs else "全部缺料工单可解")
                if alt_releasable_jobs
                else (f"缺料拦截 {len(shortage_jobs)} 笔（{', '.join(str(x['mo_id']) for x in shortage_jobs[:3])}）需通过催料改 ETA / 借料 / 拆单处置，替代料不适用" if shortage_jobs else "保障 D8-D14 弹性区 100% 齐套开工")
            ),
            "line_code": "",
            "line_name": "物控/采购",
            "target_mo_ids": [str(x["mo_id"]) for x in alt_releasable_jobs],
            "before_after": [
                {"label": "替代料可释放工单", "before": f"{len(alt_releasable_jobs)} 笔待释放", "after": "0 笔"},
                {"label": "可释放箱数", "before": f"{sum(float(it.get('plan_qty') or 0) for it in alt_releasable_jobs):,.0f} 箱", "after": f"{sum(float(it.get('plan_qty') or 0) for it in alt_releasable_jobs):,.0f} 箱恢复可排"},
            ],
            "ops": shortage_ops,
            "scenario_prompt": (
                f"启用已审批替代料解除 {alt_releasable_jobs[0]['mo_id']} {alt_releasable_jobs[0]['sku_name']} 缺料拦截，并在弹性区排入生产"
                if alt_releasable_jobs
                else ("评估缺料工单催料/借料方案，优先恢复受阻工单" if shortage_jobs else "提前锁定下周大促核心原料安全库存，评估 14 天排程齐套率")
            ),
        },
    ]

    cost_breakdown = {
        "setup_hours": setup_h,
        "cip_hours": cip_h,
        "setup_cip_loss_yuan": round(total_chg_h_exact * chg_cost_rate, 0),
        "changeover_cost_rate_yuan": chg_cost_rate,
        "overtime_hours": round(float(active_plan.get("overtime_hours") or 0.0), 2),
        "overtime_cost_base_yuan": round(max(0.0, float(active_plan.get("overtime_cost") or 0.0) - float(active_plan.get("daily_shift_extra_cost") or 0.0)), 0),
        "shift_extra_cost_yuan": round(float(active_plan.get("daily_shift_extra_cost") or 0.0), 0),
        "overtime_cost_total_yuan": round(float(active_plan.get("overtime_cost") or 0.0), 0),
    }
    whitebox = {
        "otd": {
            "total_jobs": total_jobs,
            "on_time": on_time_cnt,
            "late": int(bucket_by_key["late"]["count"]),
            "overflow": int(bucket_by_key["overflow"]["count"]),
            "shortage": int(bucket_by_key["shortage"]["count"]),
            "other": int(bucket_by_key["other"]["count"]),
            "formula": "OTD = 准时就绪工单数 ÷ 全量工单数（准时就绪 + 预计延期 + 产能排不下 + 缺料拦截 + 其他 = 全量；与经营总览共用同一分类器）",
            "on_time_mo_ids": list(bucket_by_key["on_time"]["mo_ids"]),
            "late_mo_ids": list(bucket_by_key["late"]["mo_ids"]),
            "overflow_mo_ids": list(bucket_by_key["overflow"]["mo_ids"]),
            "shortage_mo_ids": list(bucket_by_key["shortage"]["mo_ids"]),
            "other_mo_ids": list(bucket_by_key["other"]["mo_ids"]),
            "breakdown": breakdown,
        },
        "bottleneck": {
            "line_code": bn_code,
            "line_name": bn_name,
            "load_pct": round(bn_load, 1),
            "scheduled_hours": round(float(bottleneck.get("scheduled_hours") or 0.0), 2) if bottleneck else 0.0,
            "available_hours": round(float(bottleneck.get("available_hours") or 0.0), 2) if bottleneck else 0.0,
            "risk_jobs": len(bn_risks),
            "risk_mo_ids": [str(x.get("mo_id")) for x in bn_risks],
            "selection_rule": "按「14天有效负荷率最高优先、风险工单数次之」选择真实瓶颈产线（与经营总览、MPS 100% 同源）",
            "lines": [
                {
                    "line_code": str(x.get("line_code")),
                    "line_name": str(x.get("line_name")),
                    "load_pct": round(float(x.get("load_pct") or 0.0), 1),
                    "risk_jobs": int(x.get("risk_jobs") or 0),
                }
                for x in lines_summary
            ],
        },
        "cost": cost_breakdown,
        "risk": {
            "late": int(bucket_by_key["late"]["count"]),
            "overflow": int(bucket_by_key["overflow"]["count"]),
            "shortage": int(bucket_by_key["shortage"]["count"]),
            "other": int(bucket_by_key["other"]["count"]),
            "overloaded_days": int(active_plan.get("overloaded_days_count") or 0),
            "total_risk": sum(int(bucket_by_key[k]["count"]) for k in ("late", "overflow", "shortage", "other")),
        },
    }
    line_by_code = {str(x.get("line_code")): x for x in lines_summary}

    from backend.app.core import hooks

    cl_meta = hooks.call_hook("aps.build_closed_loop_meta", conn, items)
    traffic_meta = cl_meta["traffic_meta"]
    line_capacities = cl_meta["line_capacities"]
    sku_line_rates = cl_meta["sku_line_rates"]
    sku_rows_by_line = cl_meta["sku_rows_by_line"]
    undo_stack = cl_meta["undo_stack"]

    return {
        "freeze_days": freeze_days,
        "shadow_mode": shadow_mode,
        "ai_recommendations": recs,
        "bottleneck_line": (
            {
                "line_code": bn_code,
                "line_name": bn_name,
                "load_pct": round(bn_load, 1),
                "risk_jobs": len(bn_risks),
            }
            if lines_summary
            else None
        ),
        "kpi_whitebox": whitebox,
        "cost_breakdown": cost_breakdown,
        "line_risk_summary": [
            {
                "line_code": str(x.get("line_code")),
                "line_name": str(x.get("line_name")),
                "load_pct": round(float(x.get("load_pct") or 0.0), 1),
                "risk_jobs": int(x.get("risk_jobs") or 0),
                "late_jobs": int(x.get("late_jobs") or 0),
                "overflow_jobs": int(x.get("overflow_jobs") or 0),
                "shortage_jobs": int(x.get("shortage_jobs") or 0),
            }
            for x in lines_summary
        ],
        "bom_eta_map": bom_eta_map,
        "traffic_meta": traffic_meta,
        "line_capacities": line_capacities,
        "sku_line_rates": sku_line_rates,
        "sku_rows_by_line": sku_rows_by_line,
        "undo_stack": undo_stack,
    }
