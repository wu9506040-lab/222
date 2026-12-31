"""APS 工单级白盒因果追溯（Pegging & Root Cause）与三方案救火试算服务。"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any

from backend.app.services.aps_solver import OVERTIME_COST_PER_HOUR, _format_line_display

_LOG = logging.getLogger(__name__)


def get_work_order_pegging_trace(
    conn: Any,
    mo_id: str,
    *,
    factory: str = "all",
    horizon_days: int = 14,
    overview: dict[str, Any] | None = None,
    overview_loader: Any | None = None,
) -> dict[str, Any]:
    """v13.3 工单级白盒因果追溯（Pegging & Root Cause）+ 3 方案一键救火试算。"""
    if overview is not None:
        ov = overview
    elif overview_loader is not None:
        ov = overview_loader(conn, factory=factory, horizon_days=horizon_days)
    else:
        from backend.app.core import hooks

        ov = hooks.call_hook("aps.get_aps_overview", conn, factory=factory, horizon_days=horizon_days)
    ap = ov.get("active_plan") or {}
    items = ap.get("items") or []
    target = next((x for x in items if str(x.get("mo_id")) == str(mo_id)), None)
    if not target:
        return {"found": False, "mo_id": mo_id, "message": f"未在当前 14 天排程中找到工单 {mo_id}"}

    sku_id = str(target.get("sku_id") or "")
    line_code = str(target.get("line_code") or "")
    plan_qty = float(target.get("plan_qty") or 0.0)
    plan_hours = float(target.get("plan_hours") or 0.0)
    start_date = str(target.get("start_date") or "")
    end_date = str(target.get("end_date") or start_date)
    due_date = str(target.get("due_date") or "")
    on_time = bool(target.get("on_time", True))
    is_frozen = bool(target.get("is_frozen", False))

    sku_row = conn.execute(
        "SELECT sku_id, sku_name, category, main_channel, unit_price, unit_cost FROM skus WHERE sku_id = ?",
        (sku_id,),
    ).fetchone()
    sku_info = dict(sku_row) if sku_row else {}
    unit_price = float(sku_info.get("unit_price") or 0.0)
    revenue_yuan = round(plan_qty * max(0.0, unit_price), 1)

    # 读取统一策略中心费率（杜绝硬编码 ¥240/h 或 ¥380/h）
    from backend.app.services import planning_policy as _pp_trace

    _tr_pol = _pp_trace.get_shared_policy(conn)["policy"]
    ot_cost_rate = float(_tr_pol.get("overtime_cost_per_hour") or OVERTIME_COST_PER_HOUR)
    chg_cost_rate = float(_tr_pol.get("changeover_downtime_cost_per_hour") or 380.0)
    sub_default_rate = float(_tr_pol.get("subcontract_cost_per_case") or 40.0)

    # 计算交期富裕/延期小时数
    slack_h = 0.0
    try:
        from datetime import date as _dt_date
        if end_date and due_date:
            d_end = _dt_date.fromisoformat(end_date[:10])
            d_due = _dt_date.fromisoformat(due_date[:10])
            slack_h = round((d_due - d_end).days * 12.0, 1)
    except Exception:
        slack_h = 0.0 if on_time else -12.0

    # Layer 1: 需求溯源（严格按销售金额 qty * unit_price，零毛利贴皮）
    demand_pegging = {
        "mo_id": mo_id,
        "sku_id": sku_id,
        "sku_name": str(target.get("sku_name") or sku_info.get("sku_name") or sku_id),
        "category": str(sku_info.get("category") or ""),
        "channel_owner": str(sku_info.get("main_channel") or "全渠道直供"),
        "line_code": line_code,
        "plan_qty": round(plan_qty, 1),
        "plan_hours": round(plan_hours, 1),
        "start_date": start_date,
        "end_date": end_date,
        "due_date": due_date,
        "on_time": on_time,
        "status": str(target.get("status") or "已排产"),
        "slack_or_delay_hours": slack_h,
        "unit_price": round(unit_price, 2),
        "revenue_yuan": revenue_yuan,
        "late_penalty_risk_yuan": 0.0 if on_time else round(revenue_yuan * float(_tr_pol.get("late_penalty_rate") or 0.0), 1),
    }

    # Layer 2: 排程约束因果依据
    causes: list[dict[str, str]] = []
    if target.get("freeze_broken_by_downtime"):
        causes.append({
            "category": "突发故障穿透",
            "severity": "danger",
            "title": f"{line_code} 突发停机穿透冻结区顺延",
            "detail": f"该工单原处冻结区，因产线突发故障占用当日可用工时，系统按有限产能自动顺延至后续可用槽位。",
        })
    elif is_frozen:
        causes.append({
            "category": "冻结区保护",
            "severity": "info",
            "title": f"位于前 {ov.get('freeze_days', 3)} 天硬冻结区（防排程抖动）",
            "detail": "已下发备料与班组派工，正常重排保持不动以稳定现场执行。",
        })

    # 检查 BOM 物料 QMS 隔离影响
    ec = ap.get("enterprise_constraints") or {}
    qms_section = ec.get("qms_and_scrap") or {}
    qms_holds = qms_section.get("holds") or qms_section.get("quality_holds") or []
    active_hold_mats = {
        str(h.get("item_code") or h.get("material_id") or ""): h
        for h in qms_holds
        if str(h.get("status") or "").lower() in ("quarantined", "active", "隔离待检", "隔离中")
    }
    bom_rows = conn.execute("SELECT material_id, usage_per_unit FROM bom_items WHERE sku_id = ?", (sku_id,)).fetchall()
    for br in bom_rows:
        mid = str(br["material_id"])
        if mid in active_hold_mats:
            h = active_hold_mats[mid]
            causes.append({
                "category": "QMS 质量隔离",
                "severity": "warn",
                "title": f"关联物料 {mid}（{h.get('item_name') or h.get('material_name') or mid}）存在 QMS 隔离 {h.get('quarantine_qty') or h.get('quarantined_qty')}{h.get('unit', '')}",
                "detail": f"批次 {h.get('batch_no') or h.get('lot_no')} 处于质量隔离态（{h.get('reason', '待复检')}），齐套引擎已从可用现货中扣减隔离量。",
            })

    tb_saved = float(target.get("transfer_batch_saved_h") or 0.0)
    if tb_saved > 0:
        causes.append({
            "category": "BOM 转运批搭接",
            "severity": "ok",
            "title": f"已启用转运批搭接，提前释放下道工序 {tb_saved:.1f} 小时",
            "detail": "前道半成品达到转运批比例后即平行转入后道包装/灌装，缩短整体制造提前期。",
        })

    if float(target.get("setup_hours") or 0.0) > 0 or float(target.get("cip_hours") or 0.0) > 0:
        causes.append({
            "category": "换型与 CIP 序列",
            "severity": "info",
            "title": f"前置换线/CIP 清洗耗时 {float(target.get('setup_hours') or 0.0) + float(target.get('cip_hours') or 0.0):.1f} 小时",
            "detail": "按同属性/同工艺族归集排序，减少跨属性频繁换型损耗。",
        })

    if not on_time or str(target.get("status")) in ("排不下", "缺料"):
        causes.append({
            "category": "交付/瓶颈风险",
            "severity": "danger",
            "title": f"当前状态「{target.get('status')}」，距交期 {due_date} 存在交付风险",
            "detail": "建议立即试算下方「开双班 / 切替代线 / 拆单委外」3 项救火方案。",
        })

    if not causes:
        causes.append({
            "category": "有限产能排程",
            "severity": "ok",
            "title": f"按交期优先与 {line_code} 有限工时正常落位",
            "detail": f"物料齐套且未触发共享资源/暂存容积超限，当前排在 {start_date} ~ {end_date}。",
        })

    # Layer 3: 一键救火试算（开双班 / 切替代线 / 拆单委外，费率全量取自 planning_policy）
    is_shortage_mo = (
        str(target.get("status") or "") == "缺料待排"
        or str(target.get("kitting_status") or "") == "缺料"
    )
    eff_action_date = start_date or str(ov.get("start_date") or "")
    ot_hours = round(min(plan_hours, 4.0), 1)
    ot_cost = round(ot_hours * ot_cost_rate, 0)
    if is_shortage_mo:
        opt_double = {
            "option_id": "double_shift",
            "title": "本线开双班 / 加班抢产",
            "feasible": False,
            "hidden_for_shortage": True,
            "extra_cost_yuan": 0.0,
            "saved_hours": 0.0,
            "rescues_delay": False,
            "summary": "该工单受原料缺料拦截，本线加班无法解除缺料，请优先启用替代料或催料。",
            "action_params": {},
        }
    else:
        opt_double = {
            "option_id": "double_shift",
            "title": "本线开双班 / 加班抢产",
            "feasible": True,
            "hidden_for_shortage": False,
            "extra_cost_yuan": ot_cost,
            "saved_hours": ot_hours,
            "rescues_delay": (not on_time) or slack_h < 12.0,
            "summary": f"本线 {line_code} 加班 {ot_hours}h（策略费率 ¥{int(ot_cost_rate):,}/h），额外加班费 +¥{int(ot_cost):,}，可提前完工 {ot_hours}h。",
            "action_params": {
                "mo_id": mo_id,
                "line_code": line_code,
                "plan_date": eff_action_date,
                "date": eff_action_date,
                "shift_mode": "double_shift",
                "base_hours": 16,
                "overtime_hours": 0,
            },
        }

    # 查找替代产线
    alt_rows = conn.execute(
        """SELECT slr.line_code, l.line_name, slr.net_rate AS rate_per_hour
           FROM sku_line_rates slr
           JOIN production_lines l ON l.line_code = slr.line_code
           WHERE slr.sku_id = ? AND slr.line_code != ? AND COALESCE(slr.net_rate, 0) > 0 AND LOWER(COALESCE(l.status, '启用')) NOT IN ('停用', '禁用', 'inactive', 'disabled')
           ORDER BY slr.net_rate DESC LIMIT 1""",
        (sku_id, line_code),
    ).fetchone()
    if alt_rows:
        alt_lc = str(alt_rows["line_code"])
        alt_display = _format_line_display(alt_lc, str(alt_rows["line_name"] or alt_lc))
        alt_rate = max(1.0, float(alt_rows["rate_per_hour"] or 100.0))
        alt_h = round(plan_qty / alt_rate, 1)
        alt_cost = round(chg_cost_rate, 0)
        opt_alt = {
            "option_id": "alt_line",
            "title": f"切替代产线分流（→ {alt_display}）",
            "feasible": True,
            "extra_cost_yuan": alt_cost,
            "saved_hours": round(max(2.0, plan_hours * 0.5), 1),
            "rescues_delay": True,
            "summary": f"转至 {alt_display}（节拍 {alt_rate:.0f}/h，需 {alt_h}h），换型费约 ¥{int(alt_cost):,}，释放 {line_code} {plan_hours:.1f}h 负荷。",
            "action_params": {
                "mo_id": mo_id,
                "target_line": alt_lc,
                "target_line_code": alt_lc,
                "date": eff_action_date,
                "target_start_date": eff_action_date,
            },
        }
    else:
        opt_alt = {
            "option_id": "alt_line",
            "title": "切替代产线分流",
            "feasible": False,
            "extra_cost_yuan": 0.0,
            "saved_hours": 0.0,
            "rescues_delay": False,
            "summary": f"{sku_id} 当前仅配置主产线 {line_code}，无可用兼容替代产线。",
            "action_params": {},
        }

    # 查找可用委外代工厂（读取 audit_subcontracting 返回的 vendors 键）
    sub_section = ec.get("subcontracting") or {}
    sub_vendors = [
        v for v in (sub_section.get("vendors") or sub_section.get("calendars") or [])
        if str(v.get("status") or "可用") != "停用"
    ]
    if sub_vendors:
        best_v = sub_vendors[0]
        v_cap = float(best_v.get("daily_capacity_cases") or best_v.get("daily_cap_qty") or 1000.0)
        v_unit_cost = float(best_v.get("unit_cost_yuan") or sub_default_rate)
        v_cutoff = (
            str(best_v.get("cutoff_time"))
            if best_v.get("cutoff_time")
            else f"{int(best_v.get('truck_cutoff_hour') or 16):02d}:00"
        )
        sub_qty = round(max(1.0, min(plan_qty * 0.5, v_cap)), 0)
        sub_cost = round(sub_qty * v_unit_cost, 0)
        freed_h = round(plan_hours * (sub_qty / max(plan_qty, 1.0)), 1)
        opt_sub = {
            "option_id": "subcontract",
            "title": f"拆单委外（{best_v.get('vendor_name')}）",
            "feasible": True,
            "extra_cost_yuan": sub_cost,
            "saved_hours": freed_h,
            "rescues_delay": True,
            "summary": f"拆出 {int(sub_qty)} 箱发往 {best_v.get('vendor_name')}（截单 {v_cutoff}，在途 {best_v.get('transit_lead_days', 1)} 天，单箱 ¥{v_unit_cost:g}），委外费约 ¥{int(sub_cost):,}，释放厂内 {freed_h}h。",
            "action_params": {
                "vendor_code": best_v.get("vendor_code"),
                "qty": sub_qty,
                "linked_mo_id": mo_id,
                "source_mo_id": mo_id,
                "sku_id": sku_id,
                "sku_name": demand_pegging["sku_name"],
                "dispatch_date": eff_action_date,
            },
        }
    else:
        opt_sub = {
            "option_id": "subcontract",
            "title": "拆单委外加工",
            "feasible": False,
            "extra_cost_yuan": 0.0,
            "saved_hours": 0.0,
            "rescues_delay": False,
            "summary": "暂未配置可用委外代工厂日历。",
            "action_params": {},
        }

    return {
        "found": True,
        "demand_pegging": demand_pegging,
        "constraint_causes": causes,
        "rescue_options": [opt_double, opt_alt, opt_sub],
    }
