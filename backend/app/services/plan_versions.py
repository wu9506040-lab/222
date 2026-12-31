"""统一计划版本管理服务（v14.2.0）。

覆盖需求预测（demand）、主生产计划（mps）、高级排程（aps）三大计划域：
- 保存/发布正式版（生成版本号如 v2026.12-W1、记录 KPI 摘要与完整计划明细快照）
- 冻结/锁定版本（防误改）
- 任意两版本 KPI 与明细差异对比（Diff）
- 一键回滚恢复历史版本（回滚前自动留存当前态备份）
"""
from __future__ import annotations

import json
import sqlite3
from backend.app.db.repositories import demand_forecast_repo
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

_CST = ZoneInfo("Asia/Shanghai")


VALID_DOMAINS = ("demand", "mps", "aps")


class PlanVersionLockedError(ValueError):
    """计划版本已冻结：禁止改写其底层计划数据（路由层映射为 HTTP 423 / 422）。"""


def _now_iso() -> str:
    return datetime.now(_CST).strftime("%Y-%m-%d %H:%M:%S")


def ensure_version_writable(conn: sqlite3.Connection, *, domain: str = "", version_id: str | None = None) -> None:
    """写入口拦截：目标版本（或该域当前生效版本）状态为 frozen 时直接抛 PlanVersionLockedError。"""
    if version_id:
        row = conn.execute("SELECT status FROM plan_versions WHERE version_id = ?", (version_id,)).fetchone()
        if row is not None and str(row["status"]) == "frozen":
            raise PlanVersionLockedError(f"计划版本 {version_id} 已冻结锁定，禁止改写其底层计划数据")
        return
    dom = (domain or "").lower().strip()
    if not dom:
        return
    row = conn.execute(
        "SELECT status FROM plan_versions WHERE domain = ? AND is_active = 1 ORDER BY created_at DESC",
        (dom,),
    ).fetchone()
    if row is not None and str(row["status"]) == "frozen":
        raise PlanVersionLockedError(f"当前 {dom} 计划版本已冻结锁定，禁止改写底层计划数据（如需调整请先解冻或发布新版本）")


def ensure_plan_versions_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS plan_versions (
            version_id TEXT PRIMARY KEY,
            domain TEXT NOT NULL,
            version_tag TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'published',
            is_active INTEGER NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL DEFAULT '计划主管',
            created_at TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            kpi_summary_json TEXT NOT NULL DEFAULT '{}',
            snapshot_payload_json TEXT NOT NULL DEFAULT '{}'
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_plan_versions_domain_created ON plan_versions(domain, created_at DESC)"
    )


def _capture_domain_snapshot(conn: sqlite3.Connection, domain: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """采集指定计划域的当前实时 KPI 摘要与可回滚快照载荷。"""
    if domain == "demand":
        from backend.app.db.adapter import safe_execute_optional
        from backend.app.services import forecasting

        # 动态读取当前生效版本三层完整预测（基线 + 因子 + 已采纳事件 + 单 SKU 共识覆盖），不再遗漏事件/共识
        ver = forecasting._resolve_version(conn, None)
        three_rows = forecasting.get_three_layer_weekly_rows(conn, version=ver)
        three_rows = sorted(three_rows, key=lambda r: (str(r["sku_id"]), str(r["week_start"])))
        # v14.19 SSOT: 严格取前 8 周计算 future_8w_qty，绝不把 12 周总量冒充为 8 周需求
        wks_8 = set(sorted({str(r["week_start"]) for r in three_rows})[:8])
        rows_8w = [r for r in three_rows if str(r["week_start"]) in wks_8]
        total_8w_qty = round(sum(float(r.get("current_qty") or 0.0) for r in rows_8w), 1)
        sku_cnt = len({str(r["sku_id"]) for r in three_rows})
        price_map = {
            str(r["sku_id"]): float(r["unit_price"] or 80.0)
            for r in conn.execute("SELECT sku_id, unit_price FROM skus").fetchall()
        }
        total_8w_rev = round(
            sum(float(r.get("current_qty") or 0.0) * price_map.get(str(r["sku_id"]), 80.0) for r in rows_8w),
            0,
        )
        kpi = {
            "future_8w_qty": total_8w_qty,
            "future_8w_revenue_wan": round(total_8w_rev / 10000.0, 1),
            "sku_count": sku_cnt,
            "record_count": len(rows_8w),
        }

        def _dump_opt(tbl: str) -> list[dict[str, Any]]:
            cur = safe_execute_optional(conn, f"SELECT * FROM {tbl}")
            return [dict(r) for r in cur.fetchall()] if cur is not None else []

        payload = {
            "version": ver,
            "forecast_rows": [
                {
                    "sku_id": str(r["sku_id"]),
                    "week_start": str(r["week_start"]),
                    "baseline_qty": round(float(r.get("baseline_qty") or 0.0), 1),
                    "current_qty": round(float(r.get("current_qty") or 0.0), 1),
                }
                for r in three_rows
            ],
            # 快照包含已采纳事件与共识/覆盖层，回滚后需求预测、事件与共识逐行还原
            "event_weekly_impacts": _dump_opt("event_weekly_impacts"),
            "demand_events": _dump_opt("demand_events"),
            "sop_consensus": _dump_opt("sop_consensus"),
            "sku_consensus_overrides": _dump_opt("sku_consensus_overrides"),
        }
        return kpi, payload

    # mps & aps share work_orders + live APS overview KPIs；SELECT * 全列快照，
    # 覆盖 factory_code / setup_hours / notes / pinned_start_date / pinned_start_hour / exec_status / parent_mo_id 等 7 列
    from backend.app.db.adapter import safe_execute_optional
    from backend.app.services import aps as aps_svc

    ov = aps_svc.get_aps_overview(conn, factory="all", horizon_days=14)
    ap = ov.get("active_plan") or {}
    wo_cur = safe_execute_optional(conn, "SELECT * FROM work_orders ORDER BY mo_id")
    wo_rows = [dict(r) for r in wo_cur.fetchall()] if wo_cur is not None else []
    total_qty = round(sum(float(r.get("plan_qty") or 0.0) for r in wo_rows), 1)
    total_hours = round(sum(float(r.get("plan_hours") or 0.0) for r in wo_rows), 1)
    total_jobs = int(ap.get("total_jobs") or 0)
    otd_pct = round(float(ap.get("otd_pct") or 0.0), 1)
    if total_jobs == 0 and wo_rows:
        total_jobs = len(wo_rows)
        sched_cur = safe_execute_optional(conn, "SELECT COUNT(*) AS tot, SUM(CASE WHEN COALESCE(on_time, 1) = 1 THEN 1 ELSE 0 END) AS ok_cnt FROM active_aps_schedule")
        sr = sched_cur.fetchone() if sched_cur is not None else None
        if sr and int(sr["tot"] or 0) > 0:
            otd_pct = round(float(sr["ok_cnt"] or 0) / float(sr["tot"]) * 100.0, 1)
    kpi = {
        "total_jobs": total_jobs,
        "total_qty": total_qty,
        "total_hours": total_hours,
        "otd_pct": otd_pct,
        "load_pct": round(float(ap.get("load_pct") or 0.0), 1),
        "late_jobs": int(ap.get("late_jobs") or 0),
        "shortage_jobs": int(ap.get("shortage_jobs") or 0),
        "setup_cip_hours": round(float(ap.get("setup_hours") or 0.0) + float(ap.get("cip_hours") or 0.0), 1),
    }
    payload = {
        "work_orders": wo_rows,
    }
    return kpi, payload


def _ensure_initial_seed(conn: sqlite3.Connection, domain: str) -> None:
    ensure_plan_versions_table(conn)
    cnt = conn.execute("SELECT COUNT(*) FROM plan_versions WHERE domain = ?", (domain,)).fetchone()[0]
    if cnt > 0:
        return
    kpi, payload = _capture_domain_snapshot(conn, domain)
    from backend.app.db.connection import get_as_of_date

    base_day = get_as_of_date(conn)[:10]
    vid = f"VER-{domain.upper()}-202612-W1"
    from backend.app.db.repositories import platform_ops_repo
    platform_ops_repo.insert_plan_version(
        conn,
        version_id=vid,
        domain=domain,
        version_tag="v2026.12-W1 (基线版)",
        status="published",
        is_active=1,
        created_by="系统基线",
        created_at=f"{base_day} 08:30:00",
        notes="首期滚动正式基线版本，可供对比与回滚；冻结锁定需显式发布冻结版",
        kpi_summary_json=json.dumps(kpi, ensure_ascii=False),
        snapshot_payload_json=json.dumps(payload, ensure_ascii=False),
        ignore_conflict=True,
    )


def list_versions(conn: sqlite3.Connection, domain: str = "aps") -> list[dict[str, Any]]:
    dom = domain.lower().strip()
    if dom not in VALID_DOMAINS:
        raise ValueError(f"不支持的计划域：{domain}（仅支持 demand / mps / aps）")
    _ensure_initial_seed(conn, dom)
    rows = conn.execute(
        """
        SELECT version_id, domain, version_tag, status, is_active, created_by, created_at, notes, kpi_summary_json
        FROM plan_versions
        WHERE domain = ?
        ORDER BY created_at DESC, version_id DESC
        """,
        (dom,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            kpi = json.loads(str(r["kpi_summary_json"] or "{}"))
        except Exception:
            kpi = {}
        if dom in ("mps", "aps") and int(kpi.get("total_jobs") or 0) == 0:
            live_kpi, _ = _capture_domain_snapshot(conn, dom)
            if int(live_kpi.get("total_jobs") or 0) > 0:
                kpi = live_kpi
        out.append(
            {
                "version_id": str(r["version_id"]),
                "domain": str(r["domain"]),
                "version_tag": str(r["version_tag"]),
                "status": str(r["status"]),
                "is_active": bool(r["is_active"]),
                "created_by": str(r["created_by"]),
                "created_at": str(r["created_at"]),
                "notes": str(r["notes"]),
                "kpi_summary": kpi,
            }
        )
    return out


def publish_version(
    conn: sqlite3.Connection,
    *,
    domain: str,
    version_tag: str | None = None,
    freeze: bool = False,
    notes: str = "",
    actor: str = "计划主管",
) -> dict[str, Any]:
    dom = domain.lower().strip()
    if dom not in VALID_DOMAINS:
        raise ValueError(f"不支持的计划域：{domain}")
    _ensure_initial_seed(conn, dom)
    existing_cnt = conn.execute("SELECT COUNT(*) FROM plan_versions WHERE domain = ?", (dom,)).fetchone()[0]
    ts = datetime.now(_CST)
    vid = f"VER-{dom.upper()}-{ts.strftime('%Y%m%d-%H%M%S')}-{existing_cnt + 1}"
    tag = (version_tag or "").strip() or f"v2026.12-R{existing_cnt + 1}"
    status = "frozen" if freeze else "published"
    kpi, payload = _capture_domain_snapshot(conn, dom)

    from backend.app.db.repositories import platform_ops_repo
    platform_ops_repo.deactivate_plan_versions_for_domain(conn, dom)
    platform_ops_repo.insert_plan_version(
        conn,
        version_id=vid,
        domain=dom,
        version_tag=tag,
        status=status,
        is_active=1,
        created_by=actor,
        created_at=_now_iso(),
        notes=notes.strip() or ("冻结锁定正式版" if freeze else "滚动发布正式版"),
        kpi_summary_json=json.dumps(kpi, ensure_ascii=False),
        snapshot_payload_json=json.dumps(payload, ensure_ascii=False),
    )
    from backend.app.db.cache import bump_write_version

    bump_write_version(conn)
    return {
        "version_id": vid,
        "domain": dom,
        "version_tag": tag,
        "status": status,
        "is_active": True,
        "created_by": actor,
        "created_at": _now_iso(),
        "notes": notes.strip() or ("冻结锁定正式版" if freeze else "滚动发布正式版"),
        "kpi_summary": kpi,
    }


def diff_versions(conn: sqlite3.Connection, *, base_id: str, target_id: str) -> dict[str, Any]:
    ensure_plan_versions_table(conn)
    b = conn.execute("SELECT * FROM plan_versions WHERE version_id = ?", (base_id,)).fetchone()
    t = conn.execute("SELECT * FROM plan_versions WHERE version_id = ?", (target_id,)).fetchone()
    if not b or not t:
        raise ValueError("对比版本不存在，请刷新版本列表后重试")
    if str(b["domain"]) != str(t["domain"]):
        raise ValueError("仅支持同一计划域内进行版本对比")

    b_kpi = json.loads(str(b["kpi_summary_json"] or "{}"))
    t_kpi = json.loads(str(t["kpi_summary_json"] or "{}"))
    b_pay = json.loads(str(b["snapshot_payload_json"] or "{}"))
    t_pay = json.loads(str(t["snapshot_payload_json"] or "{}"))

    label_map = {
        "future_8w_qty": ("未来 8 周需求总量", "箱"),
        "future_8w_revenue_wan": ("未来 8 周预计销售金额", "万元"),
        "sku_count": ("覆盖 SKU 数", "款"),
        "total_jobs": ("14 天计划工单数", "单"),
        "total_qty": ("14 天排产总箱数", "箱"),
        "total_hours": ("14 天总排产工时", "h"),
        "otd_pct": ("14 天准时交付率 (OTD)", "%"),
        "load_pct": ("14 天全厂平均负荷", "%"),
        "late_jobs": ("延期风险工单", "单"),
        "shortage_jobs": ("缺料阻塞工单", "单"),
        "setup_cip_hours": ("换线/CIP 清洗耗时", "h"),
    }

    kpi_diffs: list[dict[str, Any]] = []
    for k, (lbl, unit) in label_map.items():
        if k in b_kpi or k in t_kpi:
            bv = float(b_kpi.get(k) or 0.0)
            tv = float(t_kpi.get(k) or 0.0)
            kpi_diffs.append(
                {
                    "key": k,
                    "label": lbl,
                    "unit": unit,
                    "base_val": round(bv, 1),
                    "target_val": round(tv, 1),
                    "delta": round(tv - bv, 1),
                }
            )

    detail_changes: list[dict[str, Any]] = []
    if str(b["domain"]) == "demand":
        b_map = {(r["sku_id"], r["week_start"]): float(r.get("current_qty", r.get("baseline_qty")) or 0.0) for r in (b_pay.get("forecast_rows") or [])}
        t_map = {(r["sku_id"], r["week_start"]): float(r.get("current_qty", r.get("baseline_qty")) or 0.0) for r in (t_pay.get("forecast_rows") or [])}
        for key in sorted(set(b_map.keys()) | set(t_map.keys())):
            bv = b_map.get(key, 0.0)
            tv = t_map.get(key, 0.0)
            if abs(tv - bv) >= 1.0:
                detail_changes.append(
                    {
                        "item": f"{key[0]} · {key[1]}",
                        "change_type": "调整",
                        "before": f"{bv:,.0f} 箱",
                        "after": f"{tv:,.0f} 箱",
                        "delta": f"{tv - bv:+,.0f} 箱",
                    }
                )
    else:
        b_wos = {str(r["mo_id"]): r for r in (b_pay.get("work_orders") or [])}
        t_wos = {str(r["mo_id"]): r for r in (t_pay.get("work_orders") or [])}
        for mid in sorted(set(b_wos.keys()) | set(t_wos.keys())):
            bw = b_wos.get(mid)
            tw = t_wos.get(mid)
            if bw is None and tw is not None:
                detail_changes.append(
                    {
                        "item": f"{mid} ({tw.get('sku_name', '')})",
                        "change_type": "新增工单",
                        "before": "—",
                        "after": f"{tw.get('line_code')} · {float(tw.get('plan_qty') or 0):,.0f}箱 · 交期{tw.get('due_date')}",
                        "delta": f"+{float(tw.get('plan_qty') or 0):,.0f} 箱",
                    }
                )
            elif bw is not None and tw is None:
                detail_changes.append(
                    {
                        "item": f"{mid} ({bw.get('sku_name', '')})",
                        "change_type": "删除工单",
                        "before": f"{bw.get('line_code')} · {float(bw.get('plan_qty') or 0):,.0f}箱",
                        "after": "已移除",
                        "delta": f"-{float(bw.get('plan_qty') or 0):,.0f} 箱",
                    }
                )
            elif bw is not None and tw is not None:
                if (
                    str(bw.get("line_code")) != str(tw.get("line_code"))
                    or str(bw.get("due_date")) != str(tw.get("due_date"))
                    or abs(float(bw.get("plan_qty") or 0) - float(tw.get("plan_qty") or 0)) >= 1.0
                ):
                    detail_changes.append(
                        {
                            "item": f"{mid} ({tw.get('sku_name', '')})",
                            "change_type": "改排/调量",
                            "before": f"{bw.get('line_code')} · {float(bw.get('plan_qty') or 0):,.0f}箱 · {bw.get('due_date')}",
                            "after": f"{tw.get('line_code')} · {float(tw.get('plan_qty') or 0):,.0f}箱 · {tw.get('due_date')}",
                            "delta": f"{float(tw.get('plan_qty') or 0) - float(bw.get('plan_qty') or 0):+,.0f} 箱",
                        }
                    )

    return {
        "domain": str(b["domain"]),
        "base": {
            "version_id": str(b["version_id"]),
            "version_tag": str(b["version_tag"]),
            "created_at": str(b["created_at"]),
            "status": str(b["status"]),
        },
        "target": {
            "version_id": str(t["version_id"]),
            "version_tag": str(t["version_tag"]),
            "created_at": str(t["created_at"]),
            "status": str(t["status"]),
        },
        "kpi_diffs": kpi_diffs,
        "detail_change_count": len(detail_changes),
        "detail_changes": detail_changes[:40],
    }


def rollback_version(
    conn: sqlite3.Connection,
    *,
    version_id: str,
    actor: str = "计划主管",
) -> dict[str, Any]:
    ensure_plan_versions_table(conn)
    row = conn.execute("SELECT * FROM plan_versions WHERE version_id = ?", (version_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到目标版本：{version_id}")
    dom = str(row["domain"])
    payload = json.loads(str(row["snapshot_payload_json"] or "{}"))

    # Auto-backup current state before rollback
    publish_version(
        conn,
        domain=dom,
        version_tag=f"auto-backup-{datetime.now().strftime('%H%M%S')}",
        freeze=False,
        notes=f"回滚至 {row['version_tag']} 前自动备份",
        actor=actor,
    )

    restored_count = 0
    if dom == "demand":
        from backend.app.db.adapter import safe_execute_optional

        snap_ver = str(payload.get("version") or "v1.0")
        for fr in (payload.get("forecast_rows") or []):
            demand_forecast_repo.update_forecast_baseline_point(
                conn,
                version=snap_ver,
                sku_id=str(fr["sku_id"]),
                week_start=str(fr["week_start"]),
                baseline_qty=float(fr["baseline_qty"]),
            )
            restored_count += 1

        # 回滚已采纳事件、共识与单 SKU 覆盖层：删除当前表行后逐行插回快照数据，保证逐箱还原
        for tbl in ("event_weekly_impacts", "demand_events", "sop_consensus", "sku_consensus_overrides"):
            rows = payload.get(tbl)
            if rows is None:
                continue
            if safe_execute_optional(conn, f"DELETE FROM {tbl}") is None:
                continue
            for r in rows:
                cols = list(r.keys())
                conn.execute(
                    f"INSERT INTO {tbl} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                    [r[c] for c in cols],
                )
    else:
        wos = payload.get("work_orders") or []
        if wos:
            from backend.app.db.repositories import work_order_repo
            restored_count += work_order_repo.restore_work_orders_snapshot(conn, wos)
            from backend.app.db.repositories.aps_schedule_repo import invalidate_active_schedule
            invalidate_active_schedule(conn, reason="plan_versions.py")

    from backend.app.db.repositories import platform_ops_repo
    platform_ops_repo.deactivate_plan_versions_for_domain(conn, dom)
    platform_ops_repo.set_plan_version_active(conn, version_id, 1)
    from backend.app.db.cache import bump_write_version

    bump_write_version(conn)
    return {
        "rolled_back_to": str(row["version_id"]),
        "version_tag": str(row["version_tag"]),
        "domain": dom,
        "restored_records": restored_count,
    }
