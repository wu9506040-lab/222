"""统一异常提醒规则与消息通知总线（全站 SSOT 同源口径：14天APS / 3仓库存健康 / V3原料齐套 / 预测漂移）。"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from backend.app.db.connection import append_audit, now_iso
from backend.app.services import aps, consensus, execution, forecasting, sop
import logging
_LOG = logging.getLogger(__name__)


def _ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS alert_rules (
            id INTEGER PRIMARY KEY,
            load_warn_pct REAL NOT NULL DEFAULT 95.0,
            inventory_min_days REAL NOT NULL DEFAULT 7.0,
            forecast_drift_pct REAL NOT NULL DEFAULT 15.0,
            notify_material_shortage INTEGER NOT NULL DEFAULT 1,
            notify_data_anomaly INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    if not conn.execute("SELECT 1 FROM alert_rules WHERE id = 1").fetchone():
        conn.execute(
            """
            INSERT INTO alert_rules
            (id, load_warn_pct, inventory_min_days, forecast_drift_pct, notify_material_shortage, notify_data_anomaly, updated_at)
            VALUES (1, 95.0, 7.0, 15.0, 1, 1, ?)
            """,
            (now_iso(),),
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_states (
            notif_key TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'unread',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_notification_states (
            user_id TEXT NOT NULL,
            notif_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'unread',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (user_id, notif_key)
        )
        """
    )


def get_alert_rules(conn: sqlite3.Connection) -> dict[str, Any]:
    from backend.app.db.adapter import safe_execute_optional
    from backend.app.db.cache import is_readonly_conn

    cur = safe_execute_optional(conn, "SELECT * FROM alert_rules WHERE id = 1")
    row = cur.fetchone() if cur is not None else None
    if row is None:
        if is_readonly_conn(conn):
            return {
                "load_warn_pct": 95.0,
                "inventory_min_days": 7.0,
                "forecast_drift_pct": 15.0,
                "notify_material_shortage": True,
                "notify_data_anomaly": True,
                "updated_at": "",
            }
        _ensure_tables(conn)
        row = conn.execute("SELECT * FROM alert_rules WHERE id = 1").fetchone()
    assert row is not None
    return {
        "load_warn_pct": float(row["load_warn_pct"]),
        "inventory_min_days": float(row["inventory_min_days"]),
        "forecast_drift_pct": float(row["forecast_drift_pct"]),
        "notify_material_shortage": bool(row["notify_material_shortage"]),
        "notify_data_anomaly": bool(row["notify_data_anomaly"]),
        "updated_at": str(row["updated_at"] or ""),
    }


def update_alert_rules(
    conn: sqlite3.Connection,
    *,
    load_warn_pct: float | None = None,
    inventory_min_days: float | None = None,
    forecast_drift_pct: float | None = None,
    notify_material_shortage: bool | None = None,
    notify_data_anomaly: bool | None = None,
    actor: str = "管理员",
) -> dict[str, Any]:
    cur = get_alert_rules(conn)
    new_load = cur["load_warn_pct"] if load_warn_pct is None else max(60.0, min(150.0, float(load_warn_pct)))
    new_inv = cur["inventory_min_days"] if inventory_min_days is None else max(1.0, min(60.0, float(inventory_min_days)))
    new_drift = cur["forecast_drift_pct"] if forecast_drift_pct is None else max(5.0, min(80.0, float(forecast_drift_pct)))
    new_mat = cur["notify_material_shortage"] if notify_material_shortage is None else bool(notify_material_shortage)
    new_data = cur["notify_data_anomaly"] if notify_data_anomaly is None else bool(notify_data_anomaly)
    ts = now_iso()

    conn.execute(
        """
        UPDATE alert_rules
        SET load_warn_pct=?, inventory_min_days=?, forecast_drift_pct=?,
            notify_material_shortage=?, notify_data_anomaly=?, updated_at=?
        WHERE id = 1
        """,
        (new_load, new_inv, new_drift, 1 if new_mat else 0, 1 if new_data else 0, ts),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="更新异常提醒规则",
        target_obj="alert_rules",
        before_val=f"负荷>{cur['load_warn_pct']}% / 库存<{cur['inventory_min_days']}天 / 漂移>{cur['forecast_drift_pct']}%",
        after_val=f"负荷>{new_load}% / 库存<{new_inv}天 / 漂移>{new_drift}%",
        approval_status="已生效",
        notes="用户自定义异常消息触发门槛",
    )
    return get_alert_rules(conn)


def _resolve_active_aps_plan(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT active_aps_plan FROM enterprise_config WHERE id = 1").fetchone()
    plan = str(row["active_aps_plan"]).strip() if (row and row["active_aps_plan"]) else ""
    return plan or "方案C"


def list_notifications(
    conn: sqlite3.Connection,
    *,
    factory: str = "all",
    include_dismissed: bool = False,
    user_id: str = "",
    user_role: str = "",
    username: str = "",
) -> dict[str, Any]:
    """严格按全站单一真值源扫描异常，并支持按用户隔离已读状态与计划变更通知回执（A18/A19）。"""
    import json as _json

    rules = get_alert_rules(conn)
    from backend.app.db.adapter import safe_execute_optional

    uid = (user_id or "").strip()
    if uid:
        st_cur = safe_execute_optional(
            conn,
            "SELECT notif_key, status FROM user_notification_states WHERE user_id = ?",
            (uid,),
        )
        state_rows = st_cur.fetchall() if st_cur is not None else []
        states = {str(r["notif_key"]): str(r["status"]) for r in state_rows}
    else:
        st_cur = safe_execute_optional(conn, "SELECT notif_key, status FROM notification_states")
        state_rows = st_cur.fetchall() if st_cur is not None else []
        states = {str(r["notif_key"]): str(r["status"]) for r in state_rows}

    raw_items: list[dict[str, Any]] = []

    # 0. 计划变更通知与回执（A18：按角色/个人推送，支持已读回执）
    n_cur = safe_execute_optional(
        conn,
        """
        SELECT notice_id, event_type, target_obj, summary, detail,
               target_roles_json, target_users_json, ack_users_json, route, creator, created_at
        FROM plan_change_notices
        ORDER BY created_at DESC
        LIMIT 20
        """,
    )
    if n_cur is not None:
        uname = (username or "").strip().lower()
        urole = (user_role or "").strip()
        for nr in n_cur.fetchall():
            try:
                roles = [str(x) for x in (_json.loads(str(nr["target_roles_json"] or "[]")) or [])]
            except Exception as _exc:
                _LOG.debug("parse target_roles_json failed: %s", _exc)
                roles = []
            try:
                users = [str(x).lower() for x in (_json.loads(str(nr["target_users_json"] or "[]")) or [])]
            except Exception as _exc:
                _LOG.debug("parse target_users_json failed: %s", _exc)
                users = []
            try:
                acks = _json.loads(str(nr["ack_users_json"] or "[]")) or []
            except Exception as _exc:
                _LOG.debug("parse ack_users_json failed: %s", _exc)
                acks = []
            visible = (
                not urole
                or urole == "管理层"
                or "all" in roles
                or (urole and urole in roles)
                or (uname and uname in users)
            )
            if not visible:
                continue
            acked_by_me = bool(uname and any(str(a.get("username") or "").lower() == uname for a in acks if isinstance(a, dict)))
            raw_items.append({
                "notif_key": f"NOTICE_{nr['notice_id']}",
                "notice_id": str(nr["notice_id"]),
                "category": str(nr["event_type"] or "计划变更"),
                "severity": "高" if "急单" in str(nr["event_type"] or "") else "中",
                "title": str(nr["summary"] or ""),
                "detail": str(nr["detail"] or f"关联对象：{nr['target_obj']} · 发起人：{nr['creator']}"),
                "route": str(nr["route"] or "/workspace?tab=approvals"),
                "action_label": "查看变更回执",
                "acked_by_me": acked_by_me,
                "ack_count": len(acks),
                "created_at": str(nr["created_at"] or ""),
            })

    # 1. 14 天产线超载提醒（动态读取 enterprise_config.active_aps_plan，不再硬编码 方案C；严禁读路径造数）
    active_plan_id = _resolve_active_aps_plan(conn)
    aps_ov = aps.get_aps_overview(conn, factory=factory, plan_id=active_plan_id, horizon_days=14, include_alternatives=False)
    active = aps_ov["active_plan"]
    for ls in active.get("line_summary") or []:
        lp = float(ls.get("load_pct") or 0.0)
        if lp >= rules["load_warn_pct"]:
            raw_items.append({
                "notif_key": f"LINE_LOAD_{ls['line_code']}",
                "category": "产能超载",
                "severity": "高" if lp >= 105 else "中",
                "title": f"{ls['line_name']} 14天负荷达到 {lp:.1f}%",
                "detail": f"已超过设定警戒线 {rules['load_warn_pct']:.0f}%（已排 {ls['scheduled_hours']}h / 可用 {ls['available_hours']}h），可在排产页调班次或分流。",
                "route": "/aps",
                "action_label": "去排产处理",
            })

    # 2. 14 天红灯延期/故障受阻工单提醒
    late_mos = [x for x in (active.get("items") or []) if x.get("status") == "已排产" and x.get("on_time") is False]
    if late_mos:
        sample_mo = "、".join(f"{x['mo_id']}({x['sku_name']})" for x in late_mos[:2])
        raw_items.append({
            "notif_key": f"APS_LATE_{len(late_mos)}",
            "category": "交期预警",
            "severity": "高",
            "title": f"{len(late_mos)} 张排产工单存在交期延误风险",
            "detail": f"涉及 {sample_mo}，当前 14 天交付达成率 {active['otd_pct']}%，可前往甘特图调整检修或跨线分流。",
            "route": "/aps",
            "action_label": "定位异常工单",
        })

    # 3. 物料齐套提醒（严格使用 V3 同源口径，与库存健康 / 驾驶舱 / APS 一致）
    mat_v3 = sop.get_materials_v3(conn, factory=factory)
    if rules["notify_material_shortage"]:
        short_mats = [m for m in (mat_v3.get("materials") or []) if m.get("status") == "缺料"]
        blocked_wo_cnt = int(mat_v3["kpis"].get("blocked_wo_count") or 0)
        if short_mats or blocked_wo_cnt > 0:
            sample = "、".join(str(m.get("material_name") or m.get("material_id")) for m in short_mats[:3])
            raw_items.append({
                "notif_key": f"MAT_SHORTAGE_{len(short_mats)}_{blocked_wo_cnt}",
                "category": "物料齐套",
                "severity": "高",
                "title": f"{len(short_mats)} 种原料缺料 · 拦截 {blocked_wo_cnt} 张工单",
                "detail": f"涉及 {sample} 等（14天齐套率 {mat_v3['kpis']['kitting_rate_pct']}%），可一键启用已审批替代料释放产能。",
                "route": "/sop",
                "action_label": "查看齐套与替代料",
            })

    # 4. 3 仓成品库存缺货与临期预警（严格使用 get_inventory_health_v3 SSOT）
    inv_v3 = sop.get_inventory_health_v3(conn, factory=factory)
    shortage_bucket = next((b for b in (inv_v3["kpis"].get("health_buckets") or []) if b.get("key") == "shortage"), None)
    shortage_slots = int(shortage_bucket["count"]) if shortage_bucket else 0
    low_prods = [
        p for p in (inv_v3.get("products") or [])
        if p.get("status") in ("缺货断档", "分仓缺货") or float(p.get("dos_days") or 999.0) < rules["inventory_min_days"]
    ]
    if shortage_slots > 0 or low_prods:
        sample_fg = "、".join(str(x.get("sku_name") or x.get("sku_id")) for x in low_prods[:3])
        raw_items.append({
            "notif_key": f"LOW_FG_{shortage_slots}",
            "category": "库存预警",
            "severity": "高" if shortage_slots >= 3 else "中",
            "title": f"{shortage_slots} 项分仓库存缺货断档（全网周转 {inv_v3['kpis']['dos_days']} 天）",
            "detail": f"重点关注 {sample_fg}，建议优先评估跨仓调拨或安排补产。",
            "route": "/sop",
            "action_label": "去库存健康处置",
        })

    near_exp_qty = float(inv_v3["kpis"]["expiry_risk"].get("near_expiry_qty") or 0.0)
    near_exp_cnt = int(inv_v3["kpis"]["expiry_risk"].get("near_expiry_count") or 0)
    if near_exp_qty > 0:
        raw_items.append({
            "notif_key": f"NEAR_EXPIRY_{near_exp_cnt}",
            "category": "效期预警",
            "severity": "中",
            "title": f"{near_exp_cnt} 批成品触发临期预警（合计 {near_exp_qty:,.0f} 箱）",
            "detail": f"剩余保质期低于商超允收红线（{inv_v3['kpis']['expiry_risk'].get('shelf_life_rule', '< 1/3 保质期')}），建议安排促销消化。",
            "route": "/sop",
            "action_label": "查看临期清仓",
        })

    # 5. 预测漂移预警（读取 alert_rules.forecast_drift_pct 真实触发）
    drift_thresh = float(rules.get("forecast_drift_pct") or 15.0)
    try:
        wape_4w, bias_4w = consensus.recent_backtest(conn, factory=factory)
        dem_ov = forecasting.get_demand_overview(conn, factory=factory)
        drifted_skus = [
            s for s in (dem_ov.get("skus") or [])
            if str(s.get("status") or "") != "停产"
            and (
                abs(float(s.get("bias") or 0.0)) >= drift_thresh
                or float(s.get("wape_baseline") or 0.0) >= drift_thresh
            )
        ]
        if abs(bias_4w) >= drift_thresh or wape_4w >= drift_thresh or drifted_skus:
            drifted_skus.sort(
                key=lambda s: max(abs(float(s.get("bias") or 0.0)), float(s.get("wape_baseline") or 0.0)),
                reverse=True,
            )
            top_sku = drifted_skus[0] if drifted_skus else None
            sample_txt = "、".join(
                f"{s['sku_name']}(WAPE {float(s.get('wape_baseline') or 0):.1f}%/Bias {float(s.get('bias') or 0):+.1f}%)"
                for s in drifted_skus[:2]
            )
            max_drift = max(
                abs(bias_4w),
                wape_4w,
                max((max(abs(float(s.get("bias") or 0.0)), float(s.get("wape_baseline") or 0.0)) for s in drifted_skus), default=0.0),
            )
            raw_items.append({
                "notif_key": f"FORECAST_DRIFT_{int(round(drift_thresh))}_{len(drifted_skus)}",
                "category": "预测漂移",
                "severity": "高" if max_drift >= drift_thresh * 1.5 else "中",
                "title": (
                    f"{len(drifted_skus)} 款商品预测误差/偏差超过 {drift_thresh:.0f}% 警戒线"
                    if drifted_skus
                    else f"集团近 4 周预测漂移达到 {max(abs(bias_4w), wape_4w):.1f}%（门槛 {drift_thresh:.0f}%）"
                ),
                "detail": (
                    f"重点单品：{sample_txt}（集团近4周 WAPE {wape_4w:.1f}% / Bias {bias_4w:+.1f}%），建议前往销售预测核查模型配置或复核事件。"
                    if sample_txt
                    else f"集团近4周 WAPE {wape_4w:.1f}%、Bias {bias_4w:+.1f}%，已超出设定漂移门槛 {drift_thresh:.0f}%。"
                ),
                "route": f"/demand?sku={top_sku['sku_id']}" if top_sku else "/demand",
                "action_label": "去预测核查",
            })
    except Exception as _exc:
        _LOG.debug("ignored non-fatal error in services/notifications.py:246: %s", _exc)

    # 6. 待确认业务/数据异常（路由统一指向合法入口 /demand /aps 或 /config?tab=data）
    if rules["notify_data_anomaly"]:
        todos = conn.execute(
            "SELECT todo_id, todo_type, title, ai_advice FROM review_todos WHERE status = '待审核' ORDER BY submitted_at DESC LIMIT 5"
        ).fetchall()
        for td in todos:
            advice = re.sub(r"^AI\s*建议[：:]\s*", "", str(td["ai_advice"] or "").strip())
            advice = advice.replace(" 件", " 箱")
            title_clean = str(td["title"] or "").replace(" 件", " 箱")
            t_type = str(td["todo_type"] or "数据异常")
            target_route = "/demand" if "需求" in t_type else ("/aps" if "产能" in t_type else "/workspace?tab=approvals")
            raw_items.append({
                "notif_key": f"TODO_{td['todo_id']}",
                "category": t_type,
                "severity": "中",
                "title": title_clean,
                "detail": advice or "系统巡检发现待确认业务异常，确认后自动更新全链路计划。",
                "route": target_route,
                "action_label": "去确认处理",
            })

    # 7. 实测节拍明显偏离提醒（成品单位统一为 箱/h，路由指向 /aps）
    drifted = [c for c in execution.compute_mes_rate_calibrations(conn, factory=factory) if c.get("needs_calibration")]
    if drifted:
        worst = max(drifted, key=lambda x: abs(float(x.get("drift_pct") or 0.0)))
        raw_items.append({
            "notif_key": f"MES_DRIFT_{worst['line_code']}",
            "category": "节拍偏差",
            "severity": "中",
            "title": f"{worst['line_name']} 实测节拍偏离 {worst['drift_pct']:+.1f}%",
            "detail": f"近 {worst['report_count']} 单实测 {worst['actual_mes_rate']} 箱/h（标准 {worst['configured_net_rate']} 箱/h），可在排产页校准节拍。",
            "route": "/aps",
            "action_label": "去排产校准",
        })

    items: list[dict[str, Any]] = []
    for it in raw_items:
        st = states.get(it["notif_key"], "unread")
        if st == "dismissed" and not include_dismissed:
            continue
        it["status"] = st
        items.append(it)

    sev_rank = {"高": 0, "中": 1, "低": 2}
    items.sort(key=lambda x: (0 if x["status"] == "unread" else 1, sev_rank.get(x["severity"], 9)))
    unread_count = sum(1 for x in items if x["status"] == "unread")

    return {
        "unread_count": unread_count,
        "total_count": len(items),
        "active_aps_plan": active_plan_id,
        "rules": rules,
        "ssot_summary": {
            "total_stock_qty": inv_v3["kpis"]["total_stock_qty"],
            "dos_days": inv_v3["kpis"]["dos_days"],
            "shortage_slots": shortage_slots,
            "near_expiry_qty": near_exp_qty,
            "kitting_rate_pct": mat_v3["kpis"]["kitting_rate_pct"],
            "blocked_wo_count": int(mat_v3["kpis"].get("blocked_wo_count") or 0),
            "blocked_work_orders": int(mat_v3["kpis"].get("blocked_wo_count") or 0),
            "otd_pct": float(active.get("otd_pct") or 0.0),
            "aps_otd_pct": float(active.get("otd_pct") or 0.0),
            "max_line_load_pct": max((float(l.get("load_pct") or 0.0) for l in (active.get("line_summary") or [])), default=0.0),
        },
        "items": items,
    }


def mark_notification(
    conn: sqlite3.Connection,
    *,
    notif_key: str | None = None,
    status: str = "read",
    mark_all: bool = False,
    factory: str = "all",
    user_id: str = "",
    user_role: str = "",
    username: str = "",
) -> dict[str, Any]:
    _ensure_tables(conn)
    eff_status = status if status in ("unread", "read", "dismissed") else "read"
    ts = now_iso()
    uid = (user_id or "").strip()

    def _upsert(k: str) -> None:
        if uid:
            conn.execute(
                """
                INSERT INTO user_notification_states (user_id, notif_key, status, updated_at)
                VALUES (?,?,?,?)
                ON CONFLICT(user_id, notif_key) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at
                """,
                (uid, k, eff_status, ts),
            )
        else:
            conn.execute(
                """
                INSERT INTO notification_states (notif_key, status, updated_at)
                VALUES (?,?,?)
                ON CONFLICT(notif_key) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at
                """,
                (k, eff_status, ts),
            )

    if mark_all:
        cur = list_notifications(
            conn,
            factory=factory,
            include_dismissed=False,
            user_id=uid,
            user_role=user_role,
            username=username,
        )
        for it in cur["items"]:
            _upsert(it["notif_key"])
    elif notif_key:
        _upsert(notif_key)

    return list_notifications(
        conn,
        factory=factory,
        user_id=uid,
        user_role=user_role,
        username=username,
    )
