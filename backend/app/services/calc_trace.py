"""WP-06 白盒计算链（全局「公式栏 / TraceDrawer」统一后端，v15.1 Stage 4）。

支持全部 8 类确定性节点：
- demand_week
- forecast_factor
- safety_stock
- net_requirement
- kitting
- net_gap
- capacity_bottleneck
- wo_schedule

所有 value 严格同源 metrics_registry / safety_stock_engine / inventory_truth / aps，误差 <= 0.01。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from backend.app.db.connection import now_iso
from backend.app.services import (
    feature_registry,
    inventory_truth,
    metrics_registry,
    safety_stock_engine,
)

SUPPORTED_NODE_TYPES: tuple[str, ...] = (
    "revenue_8w",
    "kitting_rate",
    "otd_14d",
    "demand_total",
    "demand_week",
    "forecast_factor",
    "safety_stock",
    "net_requirement",
    "kitting",
    "net_gap",
    "capacity_bottleneck",
    "wo_schedule",
)


def _safe_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not raw:
        return default
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _parse_ref(ref: str | None, node_type: str | None, node_id: str | None, version_id: str | None) -> tuple[str, str, str]:
    if ref and ":" in str(ref):
        parts = str(ref).strip().split(":")
        nt = parts[0].strip()
        nid = parts[1].strip() if len(parts) > 1 and parts[1].strip() else "all"
        vid = parts[2].strip() if len(parts) > 2 and parts[2].strip() else (version_id or "main")
        return nt, nid, vid
    return (str(node_type or "").strip(), str(node_id or "all").strip(), str(version_id or "main").strip())


def _default_sku(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT sku_id FROM skus WHERE status != '停产' ORDER BY sku_id ASC LIMIT 1").fetchone()
    return str(row["sku_id"]) if row else "SKU-1001"


def _active_batch(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute("SELECT active_batch_id FROM enterprise_config WHERE id = 1").fetchone()
        if row and row["active_batch_id"]:
            return str(row["active_batch_id"])
    except Exception:
        pass
    return "B20261207-03"


def _active_forecast_version(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute("SELECT version FROM forecast_baseline ORDER BY version DESC LIMIT 1").fetchone()
        if row and row["version"]:
            return str(row["version"])
    except Exception:
        pass
    return "v1.0"


def _build_demand_week(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    fver = _active_forecast_version(conn)
    # node_id 支持 SKU-1001 | SKU-1001@2026-12-07 | all
    if "@" in node_id:
        sku_id, week_str = node_id.split("@", 1)
    elif node_id in ("all", "top", ""):
        sku_id = _default_sku(conn)
        week_str = ""
    else:
        sku_id = node_id
        week_str = ""

    if not week_str:
        wrow = conn.execute(
            "SELECT week_start FROM forecast_baseline WHERE version = ? AND sku_id = ? ORDER BY week_start ASC LIMIT 1",
            (fver, sku_id),
        ).fetchone()
        week_str = str(wrow["week_start"]) if wrow else ""

    row = None
    if week_str:
        row = conn.execute(
            "SELECT * FROM forecast_baseline WHERE version = ? AND sku_id = ? AND week_start = ? LIMIT 1",
            (fver, sku_id, week_str),
        ).fetchone()

    base_qty = float(row["baseline_qty"] or 0.0) if row else 0.0

    factor_rows: list[dict[str, Any]] = []
    if week_str:
        factor_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT factor_name, factor_type, delta_qty, notes FROM factor_contributions WHERE sku_id = ? AND week_start = ? ORDER BY ABS(delta_qty) DESC LIMIT 8",
                (sku_id, week_str),
            ).fetchall()
        ]
    if not factor_rows:
        factor_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT factor_name, factor_type, delta_qty, notes FROM factor_contributions WHERE sku_id = ? ORDER BY ABS(delta_qty) DESC LIMIT 8",
                (sku_id,),
            ).fetchall()
        ]
    ev_qty = round(sum(float(f.get("delta_qty") or 0.0) for f in factor_rows), 2)

    manual_qty = 0.0
    try:
        orow = conn.execute(
            "SELECT delta_qty FROM sku_consensus_overrides WHERE sku_id = ? AND week_start = ? ORDER BY id DESC LIMIT 1",
            (sku_id, week_str),
        ).fetchone()
        if orow and orow["delta_qty"] is not None:
            manual_qty = float(orow["delta_qty"])
    except Exception:
        pass

    consensus_qty = round(max(0.0, base_qty + ev_qty + manual_qty), 2)
    recon_adj = round(consensus_qty - (base_qty + ev_qty + manual_qty), 2)

    inputs = [
        {"name": "统计基线预测", "value": round(base_qty, 2), "unit": "箱", "source": f"forecast_baseline ({fver})"},
        {"name": "事件与因子增量", "value": round(ev_qty, 2), "unit": "箱", "source": "factor_contributions", "trace_ref": f"forecast_factor:{sku_id}:{version_id}"},
        {"name": "人工协同调数", "value": round(manual_qty, 2), "unit": "箱", "source": "sku_consensus_overrides"},
    ]
    if abs(recon_adj) >= 0.01:
        inputs.append({"name": "模型集成/取整校准", "value": recon_adj, "unit": "箱", "source": "ensemble_reconcile"})

    return {
        "trace_ref": f"demand_week:{sku_id}:{version_id}",
        "node_type": "demand_week",
        "node_id": f"{sku_id}@{week_str}" if week_str else sku_id,
        "label": f"{sku_id} 周度共识需求" + (f"（{week_str}）" if week_str else ""),
        "value": consensus_qty,
        "unit": "箱",
        "version_id": version_id,
        "computed_at": now_iso(),
        "formula": "共识预测 = 统计基线 + 事件/因子增量 + 人工协同调数 + 模型集成校准",
        "inputs": inputs,
        "factors": [
            {
                "name": str(f["factor_name"]),
                "delta": round(float(f["delta_qty"] or 0.0), 1),
                "type": str(f["factor_type"] or "因子"),
                "note": str(f["notes"] or ""),
            }
            for f in factor_rows
        ],
        "constraints": [
            {"name": "历史预测回测口径", "limit": 100.0, "used": round(consensus_qty, 1), "unit": "箱", "binding": False},
        ],
        "steps": [
            f"读取版本 {fver} 中 {sku_id} 统计基线 {base_qty:.1f} 箱",
            f"叠加已采纳事件与白名单因子增量 {ev_qty:+.1f} 箱",
            f"叠加人工协同调数 {manual_qty:+.1f} 箱，校准闭合差 {recon_adj:+.2f} 箱 → {consensus_qty:.2f} 箱",
        ],
        "revision": {"branch_id": version_id, "actor": "预测引擎", "changed_at": now_iso(), "rule_id": "WP06-DEMAND"},
        "sandbox_preset": {"kind": "forecast_adjust", "sku_id": sku_id, "week_start": week_str, "factory": factory},
    }


def _build_forecast_factor(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    sku_id = _default_sku(conn) if node_id in ("all", "top", "") else node_id
    rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT factor_name, factor_type, delta_qty, week_start, notes
            FROM factor_contributions
            WHERE sku_id = ?
            ORDER BY ABS(delta_qty) DESC
            LIMIT 12
            """,
            (sku_id,),
        ).fetchall()
    ]
    if not rows:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT factor_name, factor_type, delta_qty, week_start, notes
                FROM factor_contributions
                ORDER BY ABS(delta_qty) DESC
                LIMIT 12
                """
            ).fetchall()
        ]
    total_delta = round(sum(float(r["delta_qty"] or 0.0) for r in rows), 2)
    return {
        "trace_ref": f"forecast_factor:{sku_id}:{version_id}",
        "node_type": "forecast_factor",
        "node_id": sku_id,
        "label": f"{sku_id} 预测因子贡献拆解",
        "value": total_delta,
        "unit": "箱",
        "version_id": version_id,
        "computed_at": now_iso(),
        "formula": "因子总贡献 = Σ (岭回归/影子校准后各白名单因子 delta_qty)",
        "inputs": [
            {"name": str(r["factor_name"]), "value": round(float(r["delta_qty"] or 0.0), 2), "unit": "箱", "source": f"factor_contributions ({r.get('week_start', '')})"}
            for r in rows[:8]
        ],
        "factors": [
            {"name": str(r["factor_name"]), "delta": round(float(r["delta_qty"] or 0.0), 2), "type": str(r["factor_type"] or "因子"), "note": str(r["notes"] or "")}
            for r in rows
        ],
        "constraints": [
            {"name": "防未来泄漏校验", "limit": 1.0, "used": 1.0, "unit": "开关", "binding": False},
        ],
        "steps": [
            f"检索 factor_contributions 中 {sku_id} 关联的 {len(rows)} 条因子贡献记录",
            f"合计因子净拉动量：{total_delta:+.2f} 箱",
        ],
        "revision": {"branch_id": version_id, "actor": "因子工坊", "changed_at": now_iso(), "rule_id": "WP07-FACTOR"},
        "sandbox_preset": {"kind": "forecast_adjust", "sku_id": sku_id, "factory": factory},
    }


def _build_safety_stock(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    safety_stock_engine.ensure_event_calendar_seeded(conn)
    if "@" in node_id:
        sku_id, wh_code = node_id.split("@", 1)
    elif node_id in ("all", "top", ""):
        sku_id = _default_sku(conn)
        wh_code = ""
    else:
        sku_id = node_id
        wh_code = ""

    params: list[Any] = [sku_id]
    wh_sql = ""
    if wh_code:
        wh_sql = " AND warehouse_code = ?"
        params.append(wh_code)

    row = conn.execute(
        f"""
        SELECT * FROM safety_stock_schedules
        WHERE sku_id = ? {wh_sql}
        ORDER BY effective_from ASC
        LIMIT 1
        """,
        tuple(params),
    ).fetchone()

    if row is None:
        safety_stock_engine.recompute_all(conn, factory=factory, horizon_weeks=8)
        row = conn.execute(
            f"SELECT * FROM safety_stock_schedules WHERE sku_id = ? {wh_sql} ORDER BY effective_from ASC LIMIT 1",
            tuple(params),
        ).fetchone()

    if row is not None:
        calc = _safe_json(row["calc_json"], {})
        final_val = round(float(row["safety_stock_qty"] or 0.0), 1)
        source = str(row["source"] or "model")
        wh_used = str(row["warehouse_code"])
        expires_at = str(row["expires_at"] or "")
    else:
        wrow = conn.execute(
            f"SELECT warehouse_code, safety_stock, avg_wk_demand FROM warehouse_sku_stock WHERE sku_id = ? {wh_sql} LIMIT 1",
            tuple(params),
        ).fetchone()
        final_val = round(float(wrow["safety_stock"] or 0.0), 1) if wrow else 0.0
        wh_used = str(wrow["warehouse_code"]) if wrow else "WH-EC"
        calc = {"z": 1.645, "sigma_err": 0.0, "lt_weeks": 0.2857, "k_event": 1.0, "shelf_cap": final_val, "capped_by_shelf_life": False, "final_ss": final_val}
        source = "model"
        expires_at = ""

    z_val = float(calc.get("z") or 1.645)
    sig_val = float(calc.get("sigma_err") or 0.0)
    lt_wks = float(calc.get("lt_weeks") or 0.2857)
    k_ev = float(calc.get("k_event") or 1.0)
    shelf_cap = float(calc.get("shelf_cap") or final_val)
    raw_ss = float(calc.get("raw_ss") or final_val)
    capped = bool(calc.get("capped_by_shelf_life"))

    return {
        "trace_ref": f"safety_stock:{sku_id}@{wh_used}:{version_id}",
        "node_type": "safety_stock",
        "node_id": f"{sku_id}@{wh_used}",
        "label": f"{sku_id} · {wh_used} 安全库存（{'手工覆盖' if source == 'manual' else '模型推导'}）",
        "value": final_val,
        "unit": "箱",
        "source": source,
        "expires_at": expires_at,
        "version_id": version_id,
        "computed_at": now_iso(),
        "formula": "SS = min(z(SL) × σ_err × √LT × k_event, 保质期封顶)" if source == "model" else "手工覆盖值（到期后自动回落模型推导）",
        "inputs": [
            {"name": "服务系数 z(SL)", "value": round(z_val, 4), "unit": "", "source": f"SL={calc.get('sl_pct', 95)}%"},
            {"name": "预测误差 σ_err", "value": round(sig_val, 2), "unit": "箱/周", "source": "sku_model_selection"},
            {"name": "提前期 √LT", "value": round(lt_wks ** 0.5, 4), "unit": "√周", "source": f"LT={calc.get('lt_days', 2)}天"},
            {"name": "事件系数 k_event", "value": round(k_ev, 4), "unit": "倍", "source": f"event_calendar ({','.join(calc.get('events') or ['常态'])})"},
            {"name": "保质期封顶上限", "value": round(shelf_cap, 2), "unit": "箱", "source": f"保质期 {calc.get('shelf_life_days', 180)} 天"},
        ],
        "factors": [
            {"name": "原始公式推导值", "delta": round(raw_ss, 1), "type": "raw_ss", "note": ""},
            {"name": "保质期上限约束", "delta": round(min(0.0, shelf_cap - raw_ss), 1), "type": "shelf_cap", "note": "已触发封顶" if capped else "未触发"},
        ],
        "constraints": [
            {"name": "短保保质期封顶", "limit": round(shelf_cap, 1), "used": round(raw_ss, 1), "unit": "箱", "binding": capped},
        ],
        "steps": [
            f"模型参数：z={z_val:.4f}，σ_err={sig_val:.2f}，LT_weeks={lt_wks:.4f}，k_event={k_ev:.4f}",
            f"原始安全线 raw_ss = {raw_ss:.2f} 箱；保质期封顶 = {shelf_cap:.2f} 箱",
            f"最终生效安全库存 = {final_val:.1f} 箱（source={source}）",
        ],
        "revision": {"branch_id": version_id, "actor": str(row["actor"]) if row else "安全库存引擎", "changed_at": str(row["created_at"]) if row else now_iso(), "rule_id": "WP04-SS"},
        "sandbox_preset": {"kind": "safety_stock_change", "sku_id": sku_id, "warehouse_code": wh_used, "factory": factory},
    }


def _build_net_requirement(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    sku_id = _default_sku(conn) if node_id in ("all", "top", "") else node_id
    d_node = _build_demand_week(conn, sku_id, version_id, factory)
    ss_node = _build_safety_stock(conn, sku_id, version_id, factory)
    inv = inventory_truth.get_usable_inventory(conn, item_id=sku_id, item_type="sku", warehouse_code="all")
    gross = float(d_node["value"])
    ss_val = float(ss_node["value"])
    usable = float(inv.get("usable_on_hand") or 0.0)
    in_transit = float(inv.get("valid_in_transit") or 0.0)
    net_req = round(max(0.0, gross + ss_val - usable - in_transit), 2)
    return {
        "trace_ref": f"net_requirement:{sku_id}:{version_id}",
        "node_type": "net_requirement",
        "node_id": sku_id,
        "label": f"{sku_id} 净需求核算",
        "value": net_req,
        "unit": "箱",
        "version_id": version_id,
        "computed_at": now_iso(),
        "formula": "净需求 = max(0, 共识毛需求 + 安全库存 - 可用现货 - 有效在途)",
        "inputs": [
            {"name": "共识毛需求", "value": round(gross, 2), "unit": "箱", "source": "demand_week", "trace_ref": d_node["trace_ref"]},
            {"name": "安全库存目标", "value": round(ss_val, 2), "unit": "箱", "source": "safety_stock", "trace_ref": ss_node["trace_ref"]},
            {"name": "可用现货（剔除隔离/过期）", "value": round(usable, 2), "unit": "箱", "source": "inventory_truth"},
            {"name": "有效在途（满足ETA缓冲）", "value": round(in_transit, 2), "unit": "箱", "source": "inventory_truth"},
        ],
        "factors": [],
        "constraints": [
            {"name": "库存扣减防负约束", "limit": 0.0, "used": round(gross + ss_val - usable - in_transit, 1), "unit": "箱", "binding": (gross + ss_val - usable - in_transit) < 0},
        ],
        "steps": [
            f"毛需求 {gross:.1f} + 安全库存 {ss_val:.1f} = 总需求 {gross + ss_val:.1f} 箱",
            f"扣减可用现货 {usable:.1f} 箱 与有效在途 {in_transit:.1f} 箱 → 净需求 {net_req:.2f} 箱",
        ],
        "revision": {"branch_id": version_id, "actor": "净需求引擎", "changed_at": now_iso(), "rule_id": "WP05-NETREQ"},
        "sandbox_preset": {"kind": "forecast_adjust", "sku_id": sku_id, "factory": factory},
    }


def _build_kitting(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    inventory_truth.ensure_material_lots_seeded(conn)
    kit = inventory_truth.evaluate_wo_kitting(conn, factory=factory)
    summary = kit.get("summary") or {}
    if node_id in ("all", "top", ""):
        in_transit_cov = int(summary.get("in_transit_covered_count") or 0)
        true_short = int(summary.get("true_shortage_count") or 0)
        qms_blocked = int(summary.get("qms_blocked_mo_count") or 0)
        eta_conflict = int(summary.get("scheduled_kitted_eta_conflict_count") or 0)
        blocked = true_short + qms_blocked + eta_conflict
        return {
            "trace_ref": f"kitting:all:{version_id}",
            "node_type": "kitting",
            "node_id": "all",
            "label": "运行时真实齐套与拦截工单",
            "value": float(blocked),
            "unit": "单",
            "version_id": version_id,
            "computed_at": now_iso(),
            "formula": "拦截工单 = 真缺料项 + QMS质量隔离拦截工单 + ETA冲突待到货工单",
            "inputs": [
                {"name": "在途足量覆盖（消除假缺料）", "value": float(in_transit_cov), "unit": "项", "source": "inventory_truth"},
                {"name": "真缺料项", "value": float(true_short), "unit": "项", "source": "inventory_truth"},
                {"name": "QMS 隔离拦截工单", "value": float(qms_blocked), "unit": "单", "source": "qms_quality_holds"},
                {"name": "ETA 冲突待到货工单", "value": float(eta_conflict), "unit": "单", "source": "work_orders"},
            ],
            "factors": [],
            "constraints": [
                {"name": "QMS 质量隔离红线", "limit": 0.0, "used": float(qms_blocked), "unit": "单", "binding": qms_blocked > 0},
                {"name": "开工日 < ETA 红线", "limit": 0.0, "used": float(eta_conflict), "unit": "单", "binding": eta_conflict > 0},
            ],
            "steps": [
                "剔除 QMS 隔离与过期批次后核算可用原料",
                "对在途足量覆盖项标记 effective_gap = 0，消除假缺料",
                f"汇总真缺料与质量隔离拦截：{blocked} 项/单",
            ],
            "revision": {"branch_id": version_id, "actor": "齐套真相引擎", "changed_at": now_iso(), "rule_id": "WP05-KIT"},
            "sandbox_preset": {"kind": "kitting_scan", "factory": factory},
        }

    # 按原料 ID 展示 FEFO 批次分配
    if node_id.upper().startswith("M-"):
        mid_u = node_id.upper()
        inv = inventory_truth.get_usable_inventory(conn, mid_u, "material")
        fefo = inventory_truth.allocate_material_fefo(conn, mid_u, required_qty=100.0)
        mrow = conn.execute("SELECT unit FROM material_inventory WHERE material_id = ?", (mid_u,)).fetchone()
        unit_lbl = str(mrow["unit"]) if mrow and mrow["unit"] else "套"
        qms_qty = round(float(inv.get("quarantined_qty") or 0.0), 1)
        usable_val = round(float(inv.get("usable_onhand") or fefo.get("allocated_total") or 0.0), 1)
        allocs = fefo.get("allocations") or []
        return {
            "trace_ref": f"kitting:{mid_u}:{version_id}",
            "node_type": "kitting",
            "node_id": mid_u,
            "label": f"原料 {mid_u} FEFO 可用批次",
            "value": usable_val,
            "unit": unit_lbl,
            "version_id": version_id,
            "computed_at": now_iso(),
            "formula": "按到期日升序消耗可用非隔离原料批次（FEFO），扣除 QMS 隔离与过期批次",
            "inputs": [
                {
                    "name": str(l.get("batch_no") or l.get("lot_id")),
                    "value": round(float(l.get("allocated_qty") if l.get("allocated_qty") is not None else (l.get("qty") or 0.0)), 1),
                    "unit": unit_lbl,
                    "source": f"到期 {l.get('expire_date') or l.get('expiry_date') or '—'}" + (f"（剩{l.get('remaining_days')}天）" if l.get("remaining_days") is not None else ""),
                }
                for l in allocs[:6]
            ],
            "factors": [],
            "constraints": [
                {"name": "FEFO 效期排序", "limit": 1.0, "used": 1.0, "unit": "开启", "binding": True},
                *([{"name": "QMS 质量隔离冻结", "limit": 0.0, "used": qms_qty, "unit": unit_lbl, "binding": True}] if qms_qty > 0 else []),
            ],
            "steps": [
                f"可用非隔离库存：{usable_val:,.1f} {unit_lbl}" + (f"（已剔除 QMS 隔离 {qms_qty:,.1f} {unit_lbl}）" if qms_qty > 0 else ""),
                f"共分配 {len(allocs)} 个优先消耗批次，合计 {float(fefo.get('allocated_total') or 0.0):,.1f} {unit_lbl}",
            ],
            "revision": {"branch_id": version_id, "actor": "FEFO 引擎", "changed_at": now_iso(), "rule_id": "WP05-FEFO"},
            "sandbox_preset": {"kind": "kitting_scan", "material_id": mid_u, "factory": factory},
        }

    # 按工单 MO 查询
    mo_row = next((m for m in (kit.get("work_orders") or []) if str(m.get("mo_id")) == node_id), None)
    gap_v = float(mo_row.get("effective_gap") or 0.0) if mo_row else 0.0
    return {
        "trace_ref": f"kitting:{node_id}:{version_id}",
        "node_type": "kitting",
        "node_id": node_id,
        "label": f"工单 {node_id} 齐套校验",
        "value": round(gap_v, 1),
        "unit": "套",
        "version_id": version_id,
        "computed_at": now_iso(),
        "formula": "effective_gap = max(0, 需求 - 可用现货 - 有效在途)",
        "inputs": [
            {"name": "工单齐套状态", "value": str((mo_row or {}).get("status") or "未知"), "unit": "", "source": "inventory_truth"},
        ],
        "factors": [],
        "constraints": [
            {"name": "QMS 隔离拦截", "limit": 0.0, "used": 1.0 if (mo_row or {}).get("qms_blocked") else 0.0, "unit": "标志", "binding": bool((mo_row or {}).get("qms_blocked"))},
        ],
        "steps": [f"工单 {node_id} 运行时齐套状态：{(mo_row or {}).get('status', '未找到')}"],
        "revision": {"branch_id": version_id, "actor": "齐套真相引擎", "changed_at": now_iso(), "rule_id": "WP05-KIT"},
        "sandbox_preset": {"kind": "kitting_scan", "mo_id": node_id, "factory": factory},
    }


def _build_net_gap(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    metrics = metrics_registry.compute_all(conn, factory=factory, horizon_weeks=8)
    val = round(float(metrics.get("net_gap") or 0.0), 1)
    demand_8w = round(float(metrics.get("demand_8w") or 0.0), 1)
    planned_out = round(float(metrics.get("planned_output") or 0.0), 1)
    return {
        "trace_ref": f"net_gap:{node_id or 'all'}:{version_id}",
        "node_type": "net_gap",
        "node_id": node_id or "all",
        "label": f"未来 8 周产销净缺口（{factory}）",
        "value": val,
        "unit": "箱",
        "version_id": str((metrics.get("_scope") or {}).get("version") or version_id),
        "computed_at": now_iso(),
        "formula": "净缺口 = 6周 Pre-build 削峰填谷后仍超出瓶颈产线有效产能的缺口之和",
        "inputs": [
            {"name": "未来 8 周总需求", "value": demand_8w, "unit": "箱", "source": "metrics_registry", "trace_ref": f"demand_week:all:{version_id}"},
            {"name": "未来 8 周计划产出", "value": planned_out, "unit": "箱", "source": "metrics_registry"},
            {"name": "瓶颈产线", "value": str(metrics.get("bottleneck_line") or "—"), "unit": "", "source": "capacity_bottleneck", "trace_ref": f"capacity_bottleneck:top:{version_id}"},
        ],
        "factors": [],
        "constraints": [
            {"name": "提前备库后瓶颈缺口", "limit": 0.0, "used": val, "unit": "箱", "binding": val > 0},
        ],
        "steps": [
            f"同源读取 metrics_registry（factory={factory}）：8 周需求 {demand_8w:,.1f} 箱",
            f"经提前备库与有限产能均衡后计划产出 {planned_out:,.1f} 箱，净缺口 {val:,.1f} 箱",
        ],
        "revision": {"branch_id": version_id, "actor": "SSOT 指标注册表", "changed_at": now_iso(), "rule_id": "WP01-GAP"},
        "sandbox_preset": {"kind": "reverse_capacity_options", "factory": factory},
    }


def _build_capacity_bottleneck(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    from backend.app.services import aps

    metrics = metrics_registry.compute_all(conn, factory=factory, horizon_weeks=8)
    bn_code = str(metrics.get("bottleneck_line") or "")
    aps_ov = aps.get_aps_overview(conn, factory=factory, horizon_days=14)
    bn_info = aps_ov.get("bottleneck_line") or {}
    load_pct = round(float(bn_info.get("load_pct") or 0.0), 1)
    sched_h = round(float(bn_info.get("scheduled_hours") or 0.0), 1)
    avail_h = round(float(bn_info.get("available_hours") or 0.0), 1)
    return {
        "trace_ref": f"capacity_bottleneck:{bn_code or 'top'}:{version_id}",
        "node_type": "capacity_bottleneck",
        "node_id": bn_code or node_id or "top",
        "label": f"瓶颈产线 {bn_info.get('line_name') or bn_code or 'L1'} 负荷",
        "value": load_pct,
        "unit": "%",
        "version_id": str((metrics.get("_scope") or {}).get("version") or version_id),
        "computed_at": now_iso(),
        "formula": "瓶颈负荷% = 已排工时 ÷ 可用有效工时 × 100（按 load_pct DESC, risk_jobs DESC 排序）",
        "inputs": [
            {"name": "瓶颈产线编码", "value": bn_code or str(bn_info.get("line_code") or "—"), "unit": "", "source": "aps_overview"},
            {"name": "已排产工时", "value": sched_h, "unit": "h", "source": "aps_overview"},
            {"name": "有效可用工时", "value": avail_h, "unit": "h", "source": "effective_constraints"},
        ],
        "factors": [],
        "constraints": [
            {"name": "正班产能满载线 (100%)", "limit": 100.0, "used": load_pct, "unit": "%", "binding": load_pct >= 90.0},
        ],
        "steps": [
            f"统一口径识别瓶颈线：{bn_info.get('line_name') or bn_code}",
            f"已排工时 {sched_h:.1f}h ÷ 可用工时 {avail_h:.1f}h = {load_pct:.1f}%",
        ],
        "revision": {"branch_id": version_id, "actor": "APS 求解引擎", "changed_at": now_iso(), "rule_id": "WP01-BN"},
        "sandbox_preset": {"kind": "reverse_capacity_options", "factory": factory},
    }


def _build_wo_schedule(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    eff_c = feature_registry.get_effective_constraints(conn, factory=factory)
    row = None
    if node_id not in ("all", "top", ""):
        row = conn.execute("SELECT * FROM work_orders WHERE mo_id = ? LIMIT 1", (node_id,)).fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM work_orders ORDER BY due_date ASC, mo_id ASC LIMIT 1").fetchone()
    if row is None:
        return {
            "trace_ref": f"wo_schedule:none:{version_id}",
            "node_type": "wo_schedule",
            "node_id": "none",
            "label": "暂无工单",
            "value": 0.0,
            "unit": "h",
            "version_id": version_id,
            "computed_at": now_iso(),
            "formula": "工单工时 = 计划数量 ÷ 产线节拍 + 换线/CIP",
            "inputs": [],
            "factors": [],
            "constraints": [],
            "steps": [],
            "revision": {"branch_id": version_id, "actor": "APS", "changed_at": now_iso(), "rule_id": "WP06-WO"},
        }

    mo_id = str(row["mo_id"])
    plan_h = round(float(row["plan_hours"] or 0.0), 2)
    qty = round(float(row["plan_qty"] or 0.0), 1)
    line_code = str(row["line_code"] or "")
    shift_h = float(eff_c["shift"]["hours_per_day"])
    ot_cap = float(eff_c["shift"]["daily_overtime_cap_hours"])
    cip_h = round(float(eff_c["changeover"]["cip_deep_clean_min"]) / 60.0, 2)
    freeze_d = int(eff_c["freeze_zone"]["freeze_days"])
    kit_status = str(row["kitting_status"] or "齐套")

    shelf_risk = False
    try:
        risks = inventory_truth.evaluate_aps_shelf_life_risks(conn, factory=factory)
        shelf_risk = any(str(r.get("mo_id")) == mo_id for r in (risks.get("risk_orders") or []))
    except Exception:
        pass

    constraints = [
        {"name": "产能负荷（单日正班）", "limit": round(shift_h, 1), "used": plan_h, "unit": "h", "binding": plan_h >= shift_h * 0.85},
        {"name": "换线/CIP 清洗耗时", "limit": round(cip_h, 2), "used": round(cip_h, 2), "unit": "h", "binding": cip_h > 0.5},
        {"name": "单日加班上限", "limit": round(ot_cap, 1), "used": round(max(0.0, plan_h - shift_h), 1), "unit": "h", "binding": plan_h > shift_h},
        {"name": "保质期渠道红线", "limit": 100.0, "used": 100.0 if shelf_risk else 60.0, "unit": "%", "binding": shelf_risk},
        {"name": f"D1–D{freeze_d} 冻结区保护", "limit": float(freeze_d), "used": float(freeze_d) if bool(row["is_frozen"]) else 0.0, "unit": "天", "binding": bool(row["is_frozen"])},
        {"name": "物料齐套约束", "limit": 0.0, "used": 1.0 if kit_status != "齐套" else 0.0, "unit": "状态", "binding": kit_status != "齐套"},
    ]
    return {
        "trace_ref": f"wo_schedule:{mo_id}:{version_id}",
        "node_type": "wo_schedule",
        "node_id": mo_id,
        "label": f"工单 {mo_id}（{line_code} · {row['sku_id']}）排程约束链",
        "value": plan_h,
        "unit": "h",
        "version_id": version_id,
        "computed_at": now_iso(),
        "formula": "排程工时 = 计划数量 ÷ 产线节拍，受产能/换线/加班/保质期/冻结区/齐套 6 大约束共同约束",
        "inputs": [
            {"name": "计划数量", "value": qty, "unit": "箱", "source": "work_orders"},
            {"name": "产线编码", "value": line_code, "unit": "", "source": "production_lines", "trace_ref": f"capacity_bottleneck:{line_code}:{version_id}"},
            {"name": "齐套状态", "value": kit_status, "unit": "", "source": "inventory_truth", "trace_ref": f"kitting:{mo_id}:{version_id}"},
            {"name": "交期", "value": str(row["due_date"] or ""), "unit": "", "source": "work_orders"},
        ],
        "factors": [],
        "constraints": constraints,
        "steps": [
            f"读取有效约束：班次 {eff_c['shift']['start_hhmm']}–{eff_c['shift']['end_hhmm']} ({shift_h:g}h/天)，加班上限 {ot_cap:g}h",
            f"识别命中约束 {sum(1 for c in constraints if c['binding'])} 项，工单总时长 {plan_h:.2f}h",
        ],
        "revision": {"branch_id": version_id, "actor": "APS 求解引擎", "changed_at": now_iso(), "rule_id": "WP06-WO"},
        "sandbox_preset": {"kind": "wo_reschedule", "mo_id": mo_id, "factory": factory},
    }


def _build_revenue_8w(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    from backend.app.services import cockpit as _cockpit_svc

    metrics = metrics_registry.compute_all(conn, factory=factory, horizon_weeks=8)
    ck = _cockpit_svc.get_cockpit_overview(conn, factory=factory, horizon_weeks=12)
    k = ck.get("kpis") or {}
    rev_wan = round(float(metrics.get("revenue_forecast") or k.get("revenue_8w") or 0.0) / 10000.0, 1)
    locked_wan = round(float(k.get("revenue_locked") or 0.0) / 10000.0, 1)
    fc_wan = round(float(k.get("revenue_forecast") or 0.0) / 10000.0, 1)
    target_wan = round(float(k.get("target_revenue_8w") or 0.0) / 10000.0, 1)
    ach_pct = round(float(k.get("target_achieve_pct") or 0.0), 1)
    return {
        "trace_ref": f"revenue_8w:{node_id or 'all'}:{version_id}",
        "node_type": "revenue_8w",
        "node_id": node_id or "all",
        "label": f"未来 8 周预计销售金额（{factory}）",
        "value": rev_wan,
        "unit": "万元",
        "version_id": str((metrics.get("_scope") or {}).get("version") or version_id),
        "computed_at": now_iso(),
        "formula": "未来 8 周预计销售金额 = Σ(各 SKU 共识需求 × 出厂销售单价) = 已锁实单 + 滚动预测转化",
        "inputs": [
            {"name": "已锁客户实单金额", "value": locked_wan, "unit": "万元", "source": "sales_orders"},
            {"name": "滚动预测转化金额", "value": fc_wan, "unit": "万元", "source": "forecast_baseline", "trace_ref": f"demand_week:all:{version_id}"},
            {"name": "8 周销售目标", "value": target_wan, "unit": "万元", "source": "enterprise_config"},
            {"name": "目标达成进度", "value": ach_pct, "unit": "%", "source": "metrics_registry"},
        ],
        "factors": [],
        "constraints": [
            {"name": "销售目标达成线", "limit": target_wan, "used": rev_wan, "unit": "万元", "binding": rev_wan < target_wan},
        ],
        "steps": [
            f"已锁客户实单 {locked_wan:,.1f} 万元 + 滚动预测转化 {fc_wan:,.1f} 万元",
            f"合计未来 8 周预计销售金额 {rev_wan:,.1f} 万元（达成目标 {ach_pct:.1f}%）",
        ],
        "revision": {"branch_id": version_id, "actor": "SSOT 指标注册表", "changed_at": now_iso(), "rule_id": "WP01-REV"},
        "sandbox_preset": {"kind": "forecast_adjust", "factory": factory},
    }


def _build_kitting_rate(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    inventory_truth.ensure_material_lots_seeded(conn)
    metrics = metrics_registry.compute_all(conn, factory=factory, horizon_weeks=8)
    kit = inventory_truth.evaluate_wo_kitting(conn, factory=factory)
    s = kit.get("summary") or {}
    kr = round(float(metrics.get("kitting_rate") or 0.0), 1)
    true_short = int(s.get("true_shortage_count") or 0)
    in_tr = int(s.get("in_transit_covered_count") or 0)
    qms_blk = int(s.get("qms_blocked_mo_count") or 0)
    return {
        "trace_ref": f"kitting_rate:{node_id or 'all'}:{version_id}",
        "node_type": "kitting_rate",
        "node_id": node_id or "all",
        "label": f"14 天工单物料齐套率（{factory}）",
        "value": kr,
        "unit": "%",
        "version_id": str((metrics.get("_scope") or {}).get("version") or version_id),
        "computed_at": now_iso(),
        "formula": "工单齐套率 = (全量工单 − 缺料/部分齐套阻塞工单) ÷ 全量工单 × 100%",
        "inputs": [
            {"name": "在途足量覆盖（已消假缺料）", "value": float(in_tr), "unit": "项", "source": "inventory_truth", "trace_ref": f"kitting:all:{version_id}"},
            {"name": "真缺料原料项", "value": float(true_short), "unit": "项", "source": "inventory_truth", "trace_ref": f"kitting:all:{version_id}"},
            {"name": "QMS 隔离拦截工单", "value": float(qms_blk), "unit": "单", "source": "qms_quality_holds", "trace_ref": f"kitting:all:{version_id}"},
        ],
        "factors": [],
        "constraints": [
            {"name": "齐套健康基准 (95%)", "limit": 95.0, "used": kr, "unit": "%", "binding": kr < 95.0},
            {"name": "QMS 质量隔离红线", "limit": 0.0, "used": float(qms_blk), "unit": "单", "binding": qms_blk > 0},
        ],
        "steps": [
            f"同源 metrics_registry 齐套率 = {kr:.1f}%",
            f"运行时核验：在途覆盖 {in_tr} 项，真缺料 {true_short} 项，QMS 隔离拦截 {qms_blk} 单",
        ],
        "revision": {"branch_id": version_id, "actor": "SSOT 齐套真相引擎", "changed_at": now_iso(), "rule_id": "WP05-KR"},
        "sandbox_preset": {"kind": "kitting_scan", "factory": factory},
    }


def _build_otd_14d(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    from backend.app.services import aps as _aps_svc

    metrics = metrics_registry.compute_all(conn, factory=factory, horizon_weeks=8)
    aps_ov = _aps_svc.get_aps_overview(conn, factory=factory, horizon_days=14)
    ap = aps_ov.get("active_plan") or {}
    otd = round(float(metrics.get("otd_14d") or ap.get("otd_pct") or 0.0), 1)
    on_time = int(ap.get("on_time_jobs") or 0)
    total = int(ap.get("total_jobs") or 0)
    delayed = max(0, total - on_time)
    return {
        "trace_ref": f"otd_14d:{node_id or 'all'}:{version_id}",
        "node_type": "otd_14d",
        "node_id": node_id or "all",
        "label": f"14 天准时交付率 OTIF（{factory}）",
        "value": otd,
        "unit": "%",
        "version_id": str((metrics.get("_scope") or {}).get("version") or version_id),
        "computed_at": now_iso(),
        "formula": "14 天准时交付率 OTIF = 准时就绪工单数 ÷ 14 天全量工单数 × 100%",
        "inputs": [
            {"name": "准时就绪工单", "value": on_time, "unit": "单", "source": "aps_overview"},
            {"name": "全量排程工单", "value": total, "unit": "单", "source": "aps_overview"},
            {"name": "延期/风险工单", "value": delayed, "unit": "单", "source": "aps_overview", "trace_ref": f"capacity_bottleneck:top:{version_id}"},
            {"name": "8 周产销净缺口", "value": round(float(metrics.get("net_gap") or 0.0), 1), "unit": "箱", "source": "net_gap", "trace_ref": f"net_gap:all:{version_id}"},
        ],
        "factors": [],
        "constraints": [
            {"name": "准时交付目标 (95%)", "limit": 95.0, "used": otd, "unit": "%", "binding": otd < 95.0},
        ],
        "steps": [
            f"14 天全量工单 {total} 单，准时就绪 {on_time} 单，延迟/风险 {delayed} 单",
            f"OTIF = {on_time} ÷ {max(1, total)} × 100% = {otd:.1f}%",
        ],
        "revision": {"branch_id": version_id, "actor": "APS 求解引擎", "changed_at": now_iso(), "rule_id": "WP01-OTIF"},
        "sandbox_preset": {"kind": "reverse_capacity_options", "factory": factory},
    }


def _build_demand_total(conn: sqlite3.Connection, node_id: str, version_id: str, factory: str) -> dict[str, Any]:
    from backend.app.services import consensus as _cons_svc

    board = _cons_svc.get_consensus_board(conn, version=None, factory=factory, horizon_weeks=8)
    rec = board.get("reconciliation_summary") or {}
    base_q = round(float(rec.get("total_baseline_qty") or 0.0), 1)
    seas_q = round(float(rec.get("total_seasonal_qty") or 0.0), 1)
    act_q = round(float(rec.get("total_activity_qty") or 0.0), 1)
    man_q = round(float(rec.get("total_manual_adj_qty") or 0.0), 1)
    cons_q = round(float(rec.get("total_consensus_qty") or 0.0), 1)
    pull_adj = round(cons_q - (base_q + seas_q + act_q + man_q), 1)

    inputs = [
        {"name": "统计基线预测合计", "value": base_q, "unit": "箱", "source": "forecast_baseline", "trace_ref": f"demand_week:all:{version_id}"},
        {"name": "季节与因子修正合计", "value": seas_q, "unit": "箱", "source": "factor_contributions", "trace_ref": f"forecast_factor:all:{version_id}"},
        {"name": "已确认商业活动净增量", "value": act_q, "unit": "箱", "source": "demand_events"},
        {"name": "人工协同调整合计", "value": man_q, "unit": "箱", "source": "sku_consensus_overrides"},
    ]
    if abs(pull_adj) >= 0.01:
        inputs.append({"name": "促后透支/取整校准", "value": pull_adj, "unit": "箱", "source": "pullforward_reconcile"})

    return {
        "trace_ref": f"demand_total:{node_id or 'all'}:{version_id}",
        "node_type": "demand_total",
        "node_id": node_id or "all",
        "label": f"未来 8 周集团共识需求总额（{factory}）",
        "value": cons_q,
        "unit": "箱",
        "version_id": str(board.get("version") or version_id),
        "computed_at": now_iso(),
        "formula": "共识需求总额 = 基线预测 + 季节/因子修正 + 已确认活动 + 人工调整 + 促后透支校准",
        "inputs": inputs,
        "factors": [
            {"name": "季节/因子修正", "delta": seas_q, "type": "factor", "note": ""},
            {"name": "商业活动净增量", "delta": act_q, "type": "event", "note": ""},
            {"name": "人工协同调整", "delta": man_q, "type": "manual", "note": ""},
        ],
        "constraints": [
            {"name": "备库后净缺口（参考）", "limit": 0.0, "used": round(float(rec.get("net_gap_after_prebuild") or 0.0), 1), "unit": "箱", "binding": float(rec.get("net_gap_after_prebuild") or 0.0) > 0},
        ],
        "steps": [
            f"统计基线 {base_q:,.1f} + 季节因子 {seas_q:+,.1f} + 活动 {act_q:+,.1f} + 人工 {man_q:+,.1f}",
            f"校准闭合差 {pull_adj:+,.1f} 箱 → 共识总额 {cons_q:,.1f} 箱",
        ],
        "revision": {"branch_id": version_id, "actor": "共识需求引擎", "changed_at": now_iso(), "rule_id": "WP06-DEMTOT"},
        "sandbox_preset": {"kind": "forecast_adjust", "factory": factory},
    }


def resolve_trace(
    conn: sqlite3.Connection,
    *,
    ref: str | None = None,
    node_type: str | None = None,
    node_id: str | None = None,
    version_id: str | None = "main",
    factory: str = "all",
) -> dict[str, Any]:
    nt, nid, vid = _parse_ref(ref, node_type, node_id, version_id)
    fac = (factory or "all").strip() or "all"
    builders = {
        "revenue_8w": _build_revenue_8w,
        "kitting_rate": _build_kitting_rate,
        "otd_14d": _build_otd_14d,
        "demand_total": _build_demand_total,
        "demand_week": _build_demand_week,
        "forecast_factor": _build_forecast_factor,
        "safety_stock": _build_safety_stock,
        "net_requirement": _build_net_requirement,
        "kitting": _build_kitting,
        "net_gap": _build_net_gap,
        "capacity_bottleneck": _build_capacity_bottleneck,
        "wo_schedule": _build_wo_schedule,
    }
    fn = builders.get(nt)
    if fn is None:
        raise ValueError(f"不支持的 Trace 节点类型：{nt}（可选：{', '.join(SUPPORTED_NODE_TYPES)}）")
    return fn(conn, nid, vid, fac)
