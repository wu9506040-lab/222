"""企业配置与排障中心（V9 扁平单一数据源）服务层。

职责：
1. 基础主数据：SKU 多单位换算、产线/班次/停机日历/换线 CIP 矩阵/工艺路线/多级 BOM 真实可维护；
2. 计划规则：唯一权威存储 planning_policies，按业务语言分组输出；兼容投影表由单一来源同步；
3. 数据治理：真实表格导入校验、脏数据隔离与可修正回写、统一变更单 Diff/审批、安全快照回滚；
4. AI 排障：LLM 配置、连接器、证据链 Trace 查询（由 tracing 模块提供）。

所有写操作严格校验、写审计日志并使排程/预测缓存失效。
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import date, timedelta
from typing import Any

from backend.app.db.adapter import table_columns, table_exists
from backend.app.db.cache import bump_write_version
from backend.app.db.connection import append_audit, now_iso

_LOG = logging.getLogger(__name__)


# ============================================================================
# 0. Schema 增量与一次性清理演示假数据
# ============================================================================

def _cols(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return set(table_columns(conn, table))
    except Exception as exc:
        _LOG.warning("_cols(%s) failed: %s", table, exc)
        return set()


def _add_col(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    try:
        if col not in _cols(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    except Exception as exc:
        _LOG.warning("_add_col(%s.%s) skipped: %s", table, col, exc)


def _flag_done(conn: sqlite3.Connection, key: str) -> bool:
    try:
        row = conn.execute("SELECT 1 FROM system_seed_flags WHERE flag_key = ?", (key,)).fetchone()
        return row is not None
    except Exception as exc:
        _LOG.warning("_flag_done(%s) failed: %s", key, exc)
        return False


def _mark_done(conn: sqlite3.Connection, key: str) -> None:
    try:
        conn.execute(
            "INSERT INTO system_seed_flags (flag_key, applied_at) VALUES (?, ?) ON CONFLICT(flag_key) DO NOTHING",
            (key, now_iso()),
        )
    except Exception as exc:
        _LOG.warning("_mark_done(%s) failed: %s", key, exc)


def ensure_config_center_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_unit_conversions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sku_id TEXT NOT NULL,
            unit_name TEXT NOT NULL,
            factor_to_base REAL NOT NULL DEFAULT 1.0,
            is_base INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            UNIQUE(sku_id, unit_name)
        )
        """
    )
    # 隔离区扩展列：保存原始行 JSON / 目标表 / 批次 / 修正回写内容，支持在线修正并真实入库
    for col, ddl in (
        ("raw_json", "TEXT NOT NULL DEFAULT ''"),
        ("target_table", "TEXT NOT NULL DEFAULT 'sales_history'"),
        ("batch_ref", "TEXT NOT NULL DEFAULT ''"),
        ("fixed_json", "TEXT NOT NULL DEFAULT ''"),
        ("resolved_by", "TEXT NOT NULL DEFAULT ''"),
    ):
        _add_col(conn, "gov_quarantine", col, ddl)
    # 统一变更单扩展列
    for col, ddl in (
        ("kind", "TEXT NOT NULL DEFAULT 'policy'"),
        ("before_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("after_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("diff_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("payload_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("decided_by", "TEXT NOT NULL DEFAULT ''"),
        ("decided_at", "TEXT NOT NULL DEFAULT ''"),
        ("snapshot_id", "TEXT NOT NULL DEFAULT ''"),
    ):
        _add_col(conn, "gov_change_requests", col, ddl)

    # 换线矩阵补充 CIP 深洗标准行（与规则同源）
    try:
        if conn.execute("SELECT 1 FROM changeover_matrix WHERE scenario = '过敏原 CIP 深洗'").fetchone() is None:
            conn.execute(
                "INSERT INTO changeover_matrix (scenario, duration_min, description, applicable) VALUES (?,?,?,?)",
                ("过敏原 CIP 深洗", 45.0, "坚果/乳制品/过敏原交叉换产深度清洗（CIP）", "涉及过敏原或跨大类换产"),
            )
    except Exception as exc:
        _LOG.warning("ensure_config_center_schema changeover_matrix seed skipped: %s", exc)

    # 清理历史演示假数据（只执行一次）
    if not _flag_done(conn, "v9_config_center_cleanup"):
        try:
            conn.execute("DELETE FROM trace_spans WHERE span_id LIKE 'SPN-DEMO-%'")
            conn.execute("DELETE FROM gov_shadow_runs")
            conn.execute("DELETE FROM gov_recon_daily")
            conn.execute("DELETE FROM gov_unit_conversions")
            conn.execute("DELETE FROM gov_quarantine WHERE source_system IN ('WMS','ERP')")
            conn.execute("DELETE FROM gov_wms_stock WHERE source = 'WMS 每日3仓汇总回传'")
        except Exception as exc:
            _LOG.warning("ensure_config_center_schema v9_config_center_cleanup skipped: %s", exc)
        _mark_done(conn, "v9_config_center_cleanup")

    # 历史沙箱签发的旧变更单没有可执行 Diff，统一归档留痕，避免在审批列表里出现「批准但无变化」
    if not _flag_done(conn, "v9_legacy_cr_archive"):
        try:
            conn.execute(
                """
                UPDATE gov_change_requests
                SET status='已归档',
                    note=CASE WHEN COALESCE(note,'') LIKE '%历史记录%' THEN note ELSE COALESCE(note,'') || '（历史记录：无逐字段 Diff，仅留痕，不参与审批）' END
                WHERE status='待审批' AND (diff_json IS NULL OR TRIM(diff_json) IN ('', '[]'))
                """
            )
        except Exception as exc:
            _LOG.warning("ensure_config_center_schema v9_legacy_cr_archive skipped: %s", exc)
        _mark_done(conn, "v9_legacy_cr_archive")

    # 清理历史前端传参异常写入的 operation_snapshots.actor='undefined'（严禁修改不可变 audit_logs）
    if not _flag_done(conn, "v9_snapshot_actor_cleanup"):
        try:
            conn.execute("UPDATE operation_snapshots SET actor='系统' WHERE LOWER(COALESCE(actor,'')) IN ('undefined','null','none','')")
        except Exception as exc:
            _LOG.warning("ensure_config_center_schema snapshot actor cleanup skipped: %s", exc)
        _mark_done(conn, "v9_snapshot_actor_cleanup")

    # V10 G-01: 清理测试脏停机记录（reason='测试'）
    try:
        conn.execute("DELETE FROM downtime_events WHERE TRIM(COALESCE(reason, '')) = '测试'")
    except Exception as exc:
        _LOG.warning("ensure_config_center_schema clean test downtime skipped: %s", exc)

    # V10 G-01: 若尚未配置任何辅助单位，自动为代表性 SKU 预置真实多单位换算示例
    try:
        aux_cnt = int(
            conn.execute("SELECT COUNT(*) AS c FROM sku_unit_conversions WHERE is_base = 0").fetchone()["c"] or 0
        )
        if aux_cnt == 0:
            ts_seed = now_iso()
            default_units = [
                ("SKU-1002", "箱", "盒", round(1.0 / 12.0, 6), "1箱=12盒"),
                ("SKU-1004", "箱", "袋", round(1.0 / 24.0, 6), "1箱=24袋"),
                ("SKU-1007", "箱", "瓶", 0.025, "1箱=40瓶"),
                ("SKU-1001", "箱", "板", 40.0, "1板=40箱"),
            ]
            for sid, base_u, aux_u, factor, note in default_units:
                if conn.execute("SELECT 1 FROM skus WHERE sku_id = ?", (sid,)).fetchone() is None:
                    continue
                conn.execute(
                    "INSERT INTO sku_unit_conversions (sku_id, unit_name, factor_to_base, is_base, notes, updated_at) VALUES (?,?,1.0,1,'基础计量单位',?) ON CONFLICT(sku_id, unit_name) DO NOTHING",
                    (sid, base_u, ts_seed),
                )
                conn.execute(
                    "INSERT INTO sku_unit_conversions (sku_id, unit_name, factor_to_base, is_base, notes, updated_at) VALUES (?,?,?,0,?,?) ON CONFLICT(sku_id, unit_name) DO NOTHING",
                    (sid, aux_u, factor, note, ts_seed),
                )
    except Exception as exc:
        _LOG.warning("ensure_config_center_schema default_units seed skipped: %s", exc)

    # WP-13: 幂等建表 processes / process_line_compat / sku_line_rates.is_enabled
    try:
        from backend.app.services import v14_1_audit_fix

        v14_1_audit_fix.ensure_wp13_master_data_schema(conn)
    except Exception as exc:
        _LOG.warning("ensure_config_center_schema wp13 schema skipped: %s", exc)

    # 同步唯一权威策略到兼容投影表（若投影缺失或不一致）
    try:
        from backend.app.services import planning_policy

        pol = planning_policy.get_shared_policy(conn)["policy"]
        planning_policy._sync_downstream_tables(conn, pol, "系统同步")
    except Exception as exc:
        _LOG.warning("ensure_config_center_schema sync planning_policy skipped: %s", exc)


# ============================================================================
# 1. SKU 级多单位换算
# ============================================================================

def _sku_base_unit(conn: sqlite3.Connection, sku_id: str) -> str:
    row = conn.execute("SELECT unit FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    return str(row["unit"] if row and row["unit"] else "箱").strip() or "箱"


def list_sku_units(conn: sqlite3.Connection, sku_id: str | None = None) -> list[dict[str, Any]]:
    """返回每个 SKU 的基础单位与换算表（无自定义换算的 SKU 以基础单位自身兜底）。"""
    ensure_config_center_schema(conn)
    where = "WHERE sku_id = ?" if sku_id else ""
    params: tuple[Any, ...] = (sku_id,) if sku_id else ()
    skus = conn.execute(
        f"SELECT sku_id, sku_name, category, unit, status FROM skus {where} ORDER BY sku_id", params
    ).fetchall()
    rows = conn.execute(
        f"SELECT * FROM sku_unit_conversions {where} ORDER BY sku_id, is_base DESC, factor_to_base, id", params
    ).fetchall()
    by_sku: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_sku.setdefault(str(r["sku_id"]), []).append(dict(r))
    out: list[dict[str, Any]] = []
    for s in skus:
        sid = str(s["sku_id"])
        base = str(s["unit"] or "箱").strip() or "箱"
        conv = by_sku.get(sid) or []
        if not conv:
            conv = [{
                "id": 0, "sku_id": sid, "unit_name": base, "factor_to_base": 1.0,
                "is_base": 1, "notes": "基础计量单位", "updated_at": "",
            }]
        out.append({
            "sku_id": sid,
            "sku_name": str(s["sku_name"] or sid),
            "category": str(s["category"] or ""),
            "status": str(s["status"] or ""),
            "base_unit": base,
            "conversions": conv,
        })
    return out


def upsert_sku_units(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    base_unit: str,
    conversions: list[dict[str, Any]],
    actor: str = "数据管理员",
) -> dict[str, Any]:
    """维护某 SKU 的任意多级单位换算（如 1箱=24瓶 / 1板=40箱 / 1捆=10包 / 1包=50粒 / kg↔吨）。"""
    ensure_config_center_schema(conn)
    sid = sku_id.strip().upper()
    sku = conn.execute("SELECT * FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if sku is None:
        raise ValueError(f"未找到 SKU：{sid}")
    base = (base_unit or "").strip() or _sku_base_unit(conn, sid)
    if not (1 <= len(base) <= 8):
        raise ValueError("基础单位名称长度须在 1~8 个字符之间")
    clean: dict[str, dict[str, Any]] = {
        base: {"unit_name": base, "factor_to_base": 1.0, "is_base": 1, "notes": "基础计量单位"},
    }
    for idx, item in enumerate(conversions or [], start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx} 行换算格式错误")
        name = str(item.get("unit_name") or "").strip()
        if not name:
            continue
        if len(name) > 10:
            raise ValueError(f"第 {idx} 行单位名过长（最多 10 个字符）")
        factor = float(item.get("factor_to_base") if item.get("factor_to_base") is not None else 1.0)
        if not (0.0 < factor <= 1e9):
            raise ValueError(f"单位「{name}」的换算系数必须为正数且在合理范围")
        if name == base:
            continue
        clean[name] = {
            "unit_name": name,
            "factor_to_base": round(factor, 6),
            "is_base": 0,
            "notes": str(item.get("notes") or "")[:120],
        }
    old_rows = [dict(r) for r in conn.execute("SELECT unit_name, factor_to_base, is_base FROM sku_unit_conversions WHERE sku_id = ? ORDER BY id", (sid,)).fetchall()]
    ts = now_iso()
    conn.execute("DELETE FROM sku_unit_conversions WHERE sku_id = ?", (sid,))
    for row in clean.values():
        conn.execute(
            "INSERT INTO sku_unit_conversions (sku_id, unit_name, factor_to_base, is_base, notes, updated_at) VALUES (?,?,?,?,?,?)",
            (sid, row["unit_name"], row["factor_to_base"], row["is_base"], row["notes"], ts),
        )
    conn.execute("UPDATE skus SET unit = ? WHERE sku_id = ?", (base, sid))
    append_audit(
        conn,
        actor=actor,
        action_type="维护SKU多单位换算",
        target_obj=f"{sid} ({sku['sku_name']})",
        before_val=" / ".join(f"1{r['unit_name']}={r['factor_to_base']:g}{_sku_base_unit(conn, sid)}" for r in old_rows[:5]) or "未配置",
        after_val=f"基础单位 {base}；" + " / ".join(f"1{u['unit_name']}={u['factor_to_base']:g}{base}" for u in clean.values() if u["unit_name"] != base)[:220],
        approval_status="已生效",
        notes="后续表格导入、库存与单据按该 SKU 换算表折算为基础单位",
    )
    bump_write_version(conn)
    return {"sku_id": sid, "base_unit": base, "conversions": list(clean.values())}


def to_base_qty(conn: sqlite3.Connection, sku_id: str, qty: float, unit: str | None) -> float:
    """把任意单位数量折算为 SKU 基础单位；未配置的异常单位抛 ValueError 供导入隔离。"""
    u = (unit or "").strip()
    base = _sku_base_unit(conn, sku_id)
    if not u or u == base:
        return round(float(qty), 4)
    row = conn.execute(
        "SELECT factor_to_base FROM sku_unit_conversions WHERE sku_id = ? AND unit_name = ?",
        (sku_id, u),
    ).fetchone()
    if row is None:
        raise ValueError(f"单位「{u}」未在 SKU {sku_id} 换算表中配置（基础单位：{base}）")
    return round(float(qty) * float(row["factor_to_base"] or 1.0), 4)


def unit_summary_text(conn: sqlite3.Connection, sku_id: str) -> str:
    base = _sku_base_unit(conn, sku_id)
    rows = conn.execute(
        "SELECT unit_name, factor_to_base FROM sku_unit_conversions WHERE sku_id = ? AND is_base = 0 ORDER BY factor_to_base",
        (sku_id,),
    ).fetchall()
    if not rows:
        return f"基础单位 {base}"
    return f"基础单位 {base}（" + "；".join(f"1{r['unit_name']}={float(r['factor_to_base']):g}{base}" for r in rows[:6]) + "）"


# ============================================================================
# 2. 基础主数据：产线 / 班次日历 / 停机 / 换线矩阵
# ============================================================================

def _natural_line_key(val: Any) -> tuple[int, str]:
    s = str(val or "").strip()
    return (int(re.sub(r"\D", "", s) or 9999), s)


def get_master_data(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_config_center_schema(conn)
    factories = [dict(r) for r in conn.execute("SELECT * FROM factories ORDER BY factory_code").fetchall()]
    lines = [dict(r) for r in conn.execute("SELECT * FROM production_lines ORDER BY line_code").fetchall()]
    lines.sort(key=lambda r: _natural_line_key(r.get("line_code")))
    shifts = [dict(r) for r in conn.execute("SELECT * FROM shifts_calendar ORDER BY id").fetchall()]
    shifts.sort(
        key=lambda r: (
            0 if str(r.get("item_type") or "") == "班次" else 1,
            0 if "全部" in str(r.get("scope") or "") else 1,
            _natural_line_key(r.get("scope")),
            int(r.get("id") or 0),
        )
    )
    downtime = [dict(r) for r in conn.execute("SELECT * FROM downtime_events ORDER BY start_date DESC, id DESC").fetchall()]
    changeover = [dict(r) for r in conn.execute("SELECT * FROM changeover_matrix ORDER BY duration_min").fetchall()]
    asymmetric = [dict(r) for r in conn.execute("SELECT * FROM sku_changeover_matrix ORDER BY line_code, from_tag, to_tag").fetchall()]
    asymmetric.sort(
        key=lambda r: (
            _natural_line_key(r.get("line_code")),
            str(r.get("from_tag") or ""),
            str(r.get("to_tag") or ""),
        )
    )
    return {
        "factories": factories,
        "lines": lines,
        "shifts": shifts,
        "downtime": downtime,
        "changeover": changeover,
        "asymmetric_changeover": asymmetric,
    }


def save_production_line(conn: sqlite3.Connection, payload: dict[str, Any], actor: str = "排程主管") -> dict[str, Any]:
    """新增或编辑产线（名称/工厂/品类/班制/日工时/周工作日/节拍/换线时长/启停）。"""
    code = str(payload.get("line_code") or "").strip().upper()
    existing = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (code,)).fetchone() if code else None
    if not code:
        if not str(payload.get("line_name") or "").strip():
            raise ValueError("新增产线必须填写产线名称")
        return _create_line(conn, payload, actor)
    if existing is None:
        return _create_line(conn, payload, actor, prefer_code=code)
    fac = str(payload.get("factory_code") or existing["factory_code"] or "").strip()
    if not fac or conn.execute("SELECT 1 FROM factories WHERE factory_code = ?", (fac,)).fetchone() is None:
        raise ValueError(f"工厂不存在：{fac or '(空)'}")
    name = str(payload.get("line_name") or existing["line_name"]).strip()
    if not name:
        raise ValueError("产线名称不能为空")
    status = str(payload.get("status") or existing["status"] or "启用").strip()
    if status not in ("启用", "停用"):
        raise ValueError("产线状态只能为 启用 / 停用")
    try:
        workdays = int(payload.get("workdays_per_wk", existing["workdays_per_wk"]))
        hpd = float(payload.get("hours_per_day", existing["hours_per_day"]))
        net_rate = float(payload.get("net_rate", existing["net_rate"]))
        eff = float(payload.get("eff_ratio", existing["eff_ratio"] or 0.95))
        chg = float(payload.get("changeover_min", existing["changeover_min"] or 15.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("产线数值字段格式错误") from exc
    if not (1 <= workdays <= 7):
        raise ValueError("每周工作日须在 1~7 天之间")
    if not (1.0 <= hpd <= 24.0):
        raise ValueError("每日工时须在 1~24 小时之间")
    if not (1.0 <= net_rate <= 100000.0):
        raise ValueError("标准节拍须在 1~100000 箱/h 之间")
    if not (0.3 <= eff <= 1.0):
        raise ValueError("有效产出率须在 0.3~1.0 之间")
    if not (0.0 <= chg <= 600.0):
        raise ValueError("换线分钟须在 0~600 之间")
    std_rate = round(net_rate / max(eff, 0.05), 2)
    weekly = round(workdays * hpd, 2)
    conn.execute(
        """
        UPDATE production_lines
        SET line_name=?, factory_code=?, category=?, shift_text=?, workdays_per_wk=?, hours_per_day=?,
            weekly_hours=?, std_rate=?, eff_ratio=?, net_rate=?, changeover_min=?, status=?, notes=?
        WHERE line_code=?
        """,
        (
            name, fac, str(payload.get("category") or existing["category"] or "通用").strip(),
            str(payload.get("shift_text") or existing["shift_text"] or f"常规班 {hpd:g}h×{workdays}天"),
            workdays, hpd, weekly, std_rate, eff, net_rate, chg, status,
            str(payload.get("notes") if payload.get("notes") is not None else (existing["notes"] or "")),
            code,
        ),
    )
    _sync_future_line_calendar(conn, code, workdays, hpd, std_rate, eff, net_rate, actor)
    append_audit(
        conn, actor=actor, action_type="编辑产线主数据", target_obj=f"{code} {name}",
        before_val=f"{existing['line_name']} / {existing['workdays_per_wk']}天×{existing['hours_per_day']}h / {existing['net_rate']}箱/h / {existing['status']}",
        after_val=f"{name} / {workdays}天×{hpd}h / {net_rate}箱/h / {status}",
        approval_status="已生效", notes="产线主数据与未来周产能日历同步更新，排程与工时负荷即时生效",
    )
    _invalidate_plan(conn)
    return {"line": dict(conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (code,)).fetchone())}


def _create_line(conn: sqlite3.Connection, payload: dict[str, Any], actor: str, prefer_code: str = "") -> dict[str, Any]:
    from backend.app.services import aps

    res = aps.create_production_line(
        conn,
        line_name=str(payload.get("line_name") or "").strip(),
        factory_code=str(payload.get("factory_code") or "").strip(),
        category=str(payload.get("category") or "通用").strip(),
        hours_per_day=float(payload.get("hours_per_day") or 8.0),
        workdays_per_wk=int(payload.get("workdays_per_wk") or 6),
        net_rate=float(payload.get("net_rate") or 95.0),
        changeover_min=float(payload.get("changeover_min") or 15.0),
        actor=actor,
    )
    code = str(res.get("line_code") or res.get("line", {}).get("line_code") or "")
    if payload.get("status") == "停用" and code:
        conn.execute("UPDATE production_lines SET status='停用' WHERE line_code = ?", (code,))
    if payload.get("shift_text") and code:
        conn.execute("UPDATE production_lines SET shift_text=? WHERE line_code=?", (str(payload["shift_text"]), code))
    line = conn.execute("SELECT * FROM production_lines WHERE line_code = ?", (code,)).fetchone()
    return {"line": dict(line) if line else {"line_code": code, **payload}}


def _sync_future_line_calendar(
    conn: sqlite3.Connection, line_code: str, workdays: int, hpd: float,
    std_rate: float, eff: float, net_rate: float, actor: str,
) -> None:
    """同步当前及未来周历，避免旧周历覆盖新产线节拍导致「改了主数据不生效」。"""
    try:
        from backend.app.services import aps as aps_service

        week_start = aps_service._resolve_plan_week_start(conn).isoformat()
    except Exception:
        week_start = date.today().isoformat()
    rows = conn.execute(
        "SELECT * FROM line_weekly_calendar WHERE line_code = ? AND week_start >= ?", (line_code, week_start)
    ).fetchall()
    for r in rows:
        base_wd = int(r["base_workdays"] or workdays)
        down = float(r["planned_downtime_h"] or 0.0) + float(r["unplanned_down_h"] or 0.0)
        avail = max(0.0, hpd * min(base_wd, workdays) - down)
        conn.execute(
            """
            UPDATE line_weekly_calendar
            SET hours_per_day=?, base_workdays=?, available_hours=?, std_rate=?, eff_ratio=?, net_rate=?,
                theoretical_cap=?, effective_cap=?
            WHERE id=?
            """,
            (
                hpd, workdays, round(avail, 2), std_rate, eff, net_rate,
                round(avail * std_rate, 1), round(avail * net_rate, 1), int(r["id"]),
            ),
        )


def save_shift_item(conn: sqlite3.Connection, payload: dict[str, Any], actor: str = "排程主管") -> dict[str, Any]:
    item_id = payload.get("id")
    item_type = str(payload.get("item_type") or "班次").strip()
    if item_type not in ("班次", "日历例外"):
        raise ValueError("类型只能为 班次 / 日历例外")
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("名称不能为空")
    time_span = str(payload.get("time_span") or "").strip()
    scope = str(payload.get("scope") or "全部产线").strip()
    overtime_ok = str(payload.get("overtime_ok") or "否").strip()
    if overtime_ok not in ("是", "否"):
        raise ValueError("是否可加班只能为 是 / 否")
    status = str(payload.get("status") or "生效").strip()
    notes = str(payload.get("notes") or "").strip()
    if item_id:
        row = conn.execute("SELECT * FROM shifts_calendar WHERE id = ?", (int(item_id),)).fetchone()
        if row is None:
            raise ValueError(f"未找到班次/日历记录 #{item_id}")
        conn.execute(
            "UPDATE shifts_calendar SET item_type=?, name=?, time_span=?, scope=?, overtime_ok=?, status=?, notes=? WHERE id=?",
            (item_type, name, time_span, scope, overtime_ok, status, notes, int(item_id)),
        )
        action, before = "编辑班次日历", f"{row['name']} / {row['time_span']} / {row['status']}"
    else:
        cur = conn.execute(
            "INSERT INTO shifts_calendar (item_type, name, time_span, scope, overtime_ok, status, notes) VALUES (?,?,?,?,?,?,?)",
            (item_type, name, time_span, scope, overtime_ok, status, notes),
        )
        item_id = cur.lastrowid
        action, before = "新增班次日历", "—"
    append_audit(conn, actor=actor, action_type=action, target_obj=f"{item_type}·{name}", before_val=before, after_val=f"{time_span} / {scope} / 加班={overtime_ok} / {status}", approval_status="已生效", notes="班次日历主数据已更新")
    _invalidate_plan(conn)
    return {"item": dict(conn.execute("SELECT * FROM shifts_calendar WHERE id = ?", (int(item_id),)).fetchone())}


def delete_shift_item(conn: sqlite3.Connection, item_id: int, actor: str = "排程主管") -> dict[str, Any]:
    row = conn.execute("SELECT * FROM shifts_calendar WHERE id = ?", (int(item_id),)).fetchone()
    if row is None:
        raise ValueError(f"未找到班次/日历记录 #{item_id}")
    conn.execute("DELETE FROM shifts_calendar WHERE id = ?", (int(item_id),))
    append_audit(conn, actor=actor, action_type="删除班次日历", target_obj=f"{row['item_type']}·{row['name']}", before_val=f"{row['time_span']}", after_val="已删除", approval_status="已生效", notes="班次日历主数据删除")
    _invalidate_plan(conn)
    return {"deleted_id": int(item_id)}


def save_downtime(conn: sqlite3.Connection, payload: dict[str, Any], actor: str = "排程主管") -> dict[str, Any]:
    """新增/编辑停机维护日历（直接维护，改完排程可用工时立即变化）。"""
    dt_id = payload.get("id")
    line_code = str(payload.get("line_code") or "").strip().upper()
    if line_code != "ALL":
        if conn.execute("SELECT 1 FROM production_lines WHERE line_code = ?", (line_code,)).fetchone() is None:
            raise ValueError(f"产线不存在：{line_code or '（空）'}")
    start_raw = str(payload.get("start_date") or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", start_raw):
        raise ValueError("停机开始日期须为 YYYY-MM-DD")
    end_raw = str(payload.get("end_date") or start_raw).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", end_raw):
        raise ValueError("停机结束日期须为 YYYY-MM-DD")
    if end_raw < start_raw:
        raise ValueError("停机结束日期不能早于开始日期")
    try:
        impact_h = float(payload.get("impact_h") if payload.get("impact_h") is not None else 4.0)
    except (TypeError, ValueError) as exc:
        raise ValueError("影响工时格式错误") from exc
    if not (0.5 <= impact_h <= 720.0):
        raise ValueError("影响工时须在 0.5~720 小时之间")
    down_type = str(payload.get("down_type") or "计划检修").strip()
    reason = str(payload.get("reason") or down_type).strip()
    event_category = str(payload.get("event_category") or "PM").strip().upper()
    if event_category not in ("PM", "BD", "PdM"):
        event_category = "PM"
    is_planned = str(payload.get("is_planned") or ("是" if event_category == "PM" else "否"))
    approver = str(payload.get("approver") or actor).strip()
    notes = str(payload.get("notes") or "").strip()
    status = str(payload.get("status") or "active").strip()
    if dt_id:
        row = conn.execute("SELECT * FROM downtime_events WHERE id = ?", (int(dt_id),)).fetchone()
        if row is None:
            raise ValueError(f"未找到停机记录 #{dt_id}")
        conn.execute(
            """
            UPDATE downtime_events
            SET line_code=?, down_type=?, start_date=?, end_date=?, impact_h=?, reason=?, is_planned=?,
                approver=?, notes=?, event_category=?, status=?, source=?
            WHERE id=?
            """,
            (line_code, down_type, start_raw, end_raw, impact_h, reason, is_planned, approver, notes, event_category, status,
             str(payload.get("source") or row["source"] or "配置中心手工维护"), int(dt_id)),
        )
        action, before = "编辑停机维护日历", f"{row['line_code']} {row['start_date']} {row['impact_h']}h"
        target_id = int(dt_id)
    else:
        cur = conn.execute(
            """
            INSERT INTO downtime_events
            (line_code, down_type, start_date, end_date, impact_h, reason, is_planned, approver, notes,
             event_category, status, degraded_speed_pct, source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,100,?)
            """,
            (line_code, down_type, start_raw, end_raw, impact_h, reason, is_planned, approver, notes,
             event_category, status, str(payload.get("source") or "配置中心手工维护")),
        )
        action, before = "新增停机维护日历", "—"
        target_id = int(cur.lastrowid)
    append_audit(conn, actor=actor, action_type=action, target_obj=f"{line_code} {start_raw}", before_val=before, after_val=f"{down_type} {impact_h:g}h ({event_category})", approval_status="已生效", notes="停机日历变更，产线可用工时与排程即时重算")
    _invalidate_plan(conn)
    return {"item": dict(conn.execute("SELECT * FROM downtime_events WHERE id = ?", (target_id,)).fetchone())}


def delete_downtime_row(conn: sqlite3.Connection, downtime_id: int, actor: str = "排程主管") -> dict[str, Any]:
    row = conn.execute("SELECT * FROM downtime_events WHERE id = ?", (int(downtime_id),)).fetchone()
    if row is None:
        raise ValueError(f"未找到停机记录 #{downtime_id}")
    conn.execute("DELETE FROM downtime_events WHERE id = ?", (int(downtime_id),))
    append_audit(conn, actor=actor, action_type="删除停机维护日历", target_obj=f"{row['line_code']} #{downtime_id}", before_val=f"{row['start_date']} {row['impact_h']}h", after_val="已删除", approval_status="已生效", notes="停机日历删除，释放可用工时")
    _invalidate_plan(conn)
    return {"deleted_id": int(downtime_id)}


def delete_asymmetric_changeover(
    conn: sqlite3.Connection,
    *,
    item_id: int | None = None,
    line_code: str = "",
    from_tag: str = "",
    to_tag: str = "",
    actor: str = "工艺工程师",
) -> dict[str, Any]:
    """删除非对称换线/CIP 矩阵行（按 id 或 (line_code, from_tag, to_tag) 定位）。"""
    row = None
    if item_id:
        row = conn.execute("SELECT * FROM sku_changeover_matrix WHERE id = ?", (int(item_id),)).fetchone()
    if row is None and from_tag and to_tag:
        lc = (line_code or "ALL").strip().upper()
        row = conn.execute(
            "SELECT * FROM sku_changeover_matrix WHERE line_code = ? AND from_tag = ? AND to_tag = ?",
            (lc, from_tag.strip(), to_tag.strip()),
        ).fetchone()
    if row is None:
        raise ValueError("未找到对应的非对称换线/CIP 矩阵记录")
    conn.execute("DELETE FROM sku_changeover_matrix WHERE id = ?", (int(row["id"]),))
    append_audit(
        conn, actor=actor, action_type="删除非对称换线/CIP矩阵",
        target_obj=f"{row['line_code']} {row['from_tag']}→{row['to_tag']}",
        before_val=f"{row['duration_min']} 分钟 · CIP={bool(row['needs_cip'])}",
        after_val="已删除", approval_status="已生效", notes="非对称换线矩阵维护",
    )
    _invalidate_plan(conn)
    return {"deleted_id": int(row["id"]), "line_code": str(row["line_code"]), "from_tag": str(row["from_tag"]), "to_tag": str(row["to_tag"])}


def delete_customer_rule(conn: sqlite3.Connection, rule_id: str, actor: str = "计划经理") -> dict[str, Any]:
    """删除客户/渠道效期允收红线规则（默认兜底规则 CSL-DEFAULT 禁止删除）。"""
    rid = str(rule_id or "").strip()
    if not rid:
        raise ValueError("rule_id 不能为空")
    if rid == "CSL-DEFAULT":
        raise ValueError("默认效期允收红线（CSL-DEFAULT）不可删除，仅可编辑")
    row = conn.execute("SELECT * FROM customer_shelf_life_rules WHERE rule_id = ?", (rid,)).fetchone()
    if row is None:
        raise ValueError(f"未找到客户效期规则：{rid}")
    conn.execute("DELETE FROM customer_shelf_life_rules WHERE rule_id = ?", (rid,))
    append_audit(
        conn, actor=actor, action_type="删除客户效期红线", target_obj=rid,
        before_val=f"{row['customer_name'] or row['channel'] or '默认'} ≥{row['min_accept_pct']}%",
        after_val="已删除", approval_status="已生效", notes="客户效期规则维护",
    )
    bump_write_version(conn)
    return {"deleted_rule_id": rid}


def save_changeover_matrix(conn: sqlite3.Connection, payload: dict[str, Any], actor: str = "工艺工程师") -> dict[str, Any]:
    """新增/编辑/删除换线 CIP 矩阵行（同时支持常规场景矩阵与非对称 SKU 标签矩阵）；与计划规则中的同名换线时长保持同源。"""
    kind = str(payload.get("kind") or "").strip().lower()
    if kind == "customer_rule_delete":
        return delete_customer_rule(conn, str(payload.get("rule_id") or ""), actor=actor)
    if kind == "asymmetric" or payload.get("asymmetric") or (payload.get("from_tag") and payload.get("to_tag")):
        if payload.get("delete") or str(payload.get("action") or "").strip().lower() == "delete":
            return delete_asymmetric_changeover(
                conn,
                item_id=int(payload["id"]) if payload.get("id") else None,
                line_code=str(payload.get("line_code") or "ALL"),
                from_tag=str(payload.get("from_tag") or ""),
                to_tag=str(payload.get("to_tag") or ""),
                actor=actor,
            )
        from backend.app.services import core_loop

        return core_loop.upsert_asymmetric_changeover(conn, payload, actor=actor)
    scenario = str(payload.get("scenario") or "").strip()
    if not scenario:
        raise ValueError("换线场景名称不能为空")
    if len(scenario) > 40:
        raise ValueError("换线场景名称最长 40 字")
    try:
        dur = float(payload.get("duration_min") if payload.get("duration_min") is not None else 15.0)
    except (TypeError, ValueError) as exc:
        raise ValueError("换线时长格式错误") from exc
    if not (0.0 <= dur <= 600.0):
        raise ValueError("换线/CIP 时长须在 0~600 分钟之间")
    desc = str(payload.get("description") or "").strip()
    applicable = str(payload.get("applicable") or "").strip()
    existing = conn.execute("SELECT * FROM changeover_matrix WHERE scenario = ?", (scenario,)).fetchone()
    if payload.get("delete"):
        if existing is None:
            raise ValueError(f"未找到换线场景：{scenario}")
        conn.execute("DELETE FROM changeover_matrix WHERE scenario = ?", (scenario,))
        append_audit(conn, actor=actor, action_type="删除换线矩阵行", target_obj=scenario, before_val=f"{existing['duration_min']} 分钟", after_val="已删除", approval_status="已生效", notes="换线矩阵维护")
        _invalidate_plan(conn)
        return {"deleted": scenario}
    if existing is None:
        conn.execute(
            "INSERT INTO changeover_matrix (scenario, duration_min, description, applicable) VALUES (?,?,?,?)",
            (scenario, round(dur, 1), desc, applicable),
        )
        before = "—"
    else:
        conn.execute(
            "UPDATE changeover_matrix SET duration_min=?, description=?, applicable=? WHERE scenario=?",
            (round(dur, 1), desc or existing["description"], applicable or existing["applicable"], scenario),
        )
        before = f"{existing['duration_min']} 分钟"
    append_audit(conn, actor=actor, action_type="维护换线/CIP矩阵", target_obj=scenario, before_val=before, after_val=f"{dur:g} 分钟", approval_status="已生效", notes="换线/CIP 矩阵与排程换线工时即时生效")
    _sync_policy_from_matrix(conn, scenario, dur, actor)
    _invalidate_plan(conn)
    return {"scenario": scenario, "duration_min": round(dur, 1), "description": desc, "applicable": applicable}


def _sync_policy_from_matrix(conn: sqlite3.Connection, scenario: str, duration_min: float, actor: str) -> None:
    """矩阵是基础主数据入口：同品类/CIP 行改动同步回唯一规则存储，保持单一事实。"""
    from backend.app.services import planning_policy

    patch: dict[str, Any] = {}
    if scenario == "同品类换 SKU":
        patch["standard_changeover_minutes"] = duration_min
    elif scenario == "过敏原 CIP 深洗" or ("CIP" in scenario.upper()):
        patch["allergen_cip_minutes"] = duration_min
    if patch:
        planning_policy.update_shared_policy(conn, patch=patch, actor=actor)


def _invalidate_plan(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM active_aps_meta")
    conn.execute("DELETE FROM active_aps_schedule")
    bump_write_version(conn)


def get_sku_line_rate_matrix(
    conn: sqlite3.Connection,
    *,
    line_code: str | None = None,
    sku_id: str | None = None,
) -> dict[str, Any]:
    """WP-13 + v15.2: 读取三层节拍联动矩阵（工艺基准 × 工艺系数 × 线效 × SKU成熟度 = 有效节拍）。"""
    from backend.app.db.migrations import ensure_v15_2_industrial_schema

    ensure_config_center_schema(conn)
    ensure_v15_2_industrial_schema(conn)
    processes = [
        dict(r)
        for r in conn.execute(
            """
            SELECT p.*,
                   COALESCE(p.process_eff_factor, 1.0) AS process_eff_factor,
                   (SELECT COUNT(*) FROM sku_line_rates r WHERE r.process_code = p.process_code AND COALESCE(r.is_enabled, 1) = 1) AS linked_pair_count,
                   (SELECT COUNT(DISTINCT r.sku_id) FROM sku_line_rates r WHERE r.process_code = p.process_code AND COALESCE(r.is_enabled, 1) = 1) AS linked_sku_count
            FROM processes p
            ORDER BY p.process_code
            """
        ).fetchall()
    ]
    compat = [
        dict(r)
        for r in conn.execute(
            """
            SELECT c.process_code, p.process_name, p.category, c.line_code,
                   COALESCE(l.line_name, c.line_code) AS line_name,
                   c.priority, c.eff_factor, c.is_enabled
            FROM process_line_compat c
            LEFT JOIN processes p ON p.process_code = c.process_code
            LEFT JOIN production_lines l ON l.line_code = c.line_code
            """
        ).fetchall()
    ]
    compat.sort(
        key=lambda r: (
            str(r.get("process_code") or ""),
            int(r.get("priority") or 99),
            _natural_line_key(r.get("line_code")),
        )
    )

    clauses: list[str] = []
    params: list[Any] = []
    if line_code and line_code.strip().lower() != "all":
        clauses.append("r.line_code = ?")
        params.append(line_code.strip().upper())
    if sku_id and sku_id.strip().lower() != "all":
        clauses.append("r.sku_id = ?")
        params.append(sku_id.strip().upper())
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT r.sku_id, COALESCE(s.sku_name, r.sku_id) AS sku_name,
                   COALESCE(s.category, '') AS category, COALESCE(s.main_line, '') AS main_line,
                   r.line_code, COALESCE(l.line_name, r.line_code) AS line_name,
                   COALESCE(l.factory_code, '') AS factory_code,
                   COALESCE(l.net_rate, 100.0) AS line_std_net_rate,
                   COALESCE(r.process_code, '') AS process_code,
                   COALESCE(p.process_name, '') AS process_name,
                   COALESCE(p.default_rate, l.net_rate, 100.0) AS process_base_rate,
                   COALESCE(p.process_eff_factor, 1.0) AS process_eff_factor,
                   COALESCE(r.sku_maturity_factor, 1.0) AS sku_maturity_factor,
                   COALESCE(r.manual_rate_override, 0) AS manual_rate_override,
                   r.net_rate, r.eff_factor, r.is_primary,
                   COALESCE(r.is_enabled, 1) AS is_enabled, r.updated_at
            FROM sku_line_rates r
            LEFT JOIN skus s ON s.sku_id = r.sku_id
            LEFT JOIN production_lines l ON l.line_code = r.line_code
            LEFT JOIN processes p ON p.process_code = r.process_code
            {where_sql}
            """,
            params,
        ).fetchall()
    ]
    for item in rows:
        item["formula_rate"] = round(
            float(item.get("process_base_rate") or 100.0)
            * float(item.get("process_eff_factor") or 1.0)
            * float(item.get("eff_factor") or 1.0)
            * float(item.get("sku_maturity_factor") or 1.0),
            2,
        )
    rows.sort(
        key=lambda r: (
            _natural_line_key(r.get("line_code")),
            -int(r.get("is_primary") or 0),
            str(r.get("sku_id") or ""),
        )
    )
    distinct_by_line: dict[str, set[float]] = {}
    for item in rows:
        distinct_by_line.setdefault(str(item["line_code"]), set()).add(float(item["net_rate"] or 0.0))

    return {
        "processes": processes,
        "process_line_compat": compat,
        "sku_line_rates": rows,
        "summary": {
            "total_pairs": len(rows),
            "enabled_pairs": sum(1 for x in rows if int(x.get("is_enabled") or 0) == 1),
            "covered_skus": len({str(x["sku_id"]) for x in rows}),
            "covered_lines": len({str(x["line_code"]) for x in rows}),
            "distinct_rates_by_line": {
                lc: len(vals)
                for lc, vals in sorted(distinct_by_line.items(), key=lambda kv: _natural_line_key(kv[0]))
            },
        },
    }


def update_process_efficiency(
    conn: sqlite3.Connection,
    *,
    process_code: str,
    default_rate: float | None = None,
    process_eff_factor: float | None = None,
    notes: str | None = None,
    actor: str = "工艺工程师",
) -> dict[str, Any]:
    """v15.2 三层节拍联动：更新工艺基准节拍或工艺效率系数，自动级联重算全部非手工覆写 SKU×产线节拍与对应产线产能。"""
    from backend.app.db.migrations import ensure_v15_2_industrial_schema

    ensure_config_center_schema(conn)
    ensure_v15_2_industrial_schema(conn)
    pcode = str(process_code or "").strip().upper()
    proc_row = conn.execute("SELECT * FROM processes WHERE process_code = ?", (pcode,)).fetchone()
    if proc_row is None:
        raise ValueError(f"未找到工艺编码：{pcode}")
    proc = dict(proc_row)
    old_base = max(1.0, float(proc.get("default_rate") or 100.0))
    old_peff = max(0.1, float(proc.get("process_eff_factor") or 1.0))

    new_base = round(float(default_rate), 2) if default_rate is not None else old_base
    new_peff = round(float(process_eff_factor), 4) if process_eff_factor is not None else old_peff
    if not (10.0 <= new_base <= 50000.0):
        raise ValueError("工艺基准节拍须在 10~50000 箱/h 之间")
    if not (0.2 <= new_peff <= 3.0):
        raise ValueError("工艺效率系数须在 0.2~3.0 之间")
    new_notes = str(notes).strip()[:300] if notes is not None else str(proc.get("notes") or "")
    ts = now_iso()

    conn.execute(
        "UPDATE processes SET default_rate = ?, process_eff_factor = ?, notes = ?, updated_at = ? WHERE process_code = ?",
        (new_base, new_peff, new_notes, ts, pcode),
    )

    ratio = (new_base * new_peff) / (old_base * old_peff)
    linked = conn.execute(
        """
        SELECT sku_id, line_code, net_rate, eff_factor,
               COALESCE(sku_maturity_factor, 1.0) AS sku_maturity_factor,
               COALESCE(manual_rate_override, 0) AS manual_rate_override
        FROM sku_line_rates
        WHERE process_code = ?
        """,
        (pcode,),
    ).fetchall()

    updated_cnt = 0
    old_sum = 0.0
    new_sum = 0.0
    for r in linked:
        old_r = float(r["net_rate"] or 0.0)
        old_sum += old_r
        if int(r["manual_rate_override"] or 0) == 1:
            new_sum += old_r
            continue
        leff = max(0.1, float(r["eff_factor"] or 1.0))
        mat_f = max(0.25, float(r["sku_maturity_factor"] or 1.0))
        calc_net = round(new_base * new_peff * leff * mat_f, 2)
        new_sum += calc_net
        conn.execute(
            "UPDATE sku_line_rates SET net_rate = ?, updated_at = ? WHERE sku_id = ? AND line_code = ?",
            (calc_net, ts, str(r["sku_id"]), str(r["line_code"])),
        )
        if table_exists(conn, "routing_operations"):
            conn.execute(
                "UPDATE routing_operations SET std_rate = ? WHERE sku_id = ? AND line_code = ?",
                (round(calc_net / 0.95, 1), str(r["sku_id"]), str(r["line_code"])),
            )
        updated_cnt += 1

    # 同步等比更新同品类产线的 net_rate，使产线级与工序级有效产能保持一致
    pcat = str(proc.get("category") or "").strip()
    updated_lines: list[str] = []
    if pcat and abs(ratio - 1.0) > 1e-4:
        line_rows = conn.execute(
            "SELECT line_code, net_rate, std_rate FROM production_lines WHERE category = ?",
            (pcat,),
        ).fetchall()
        for lr in line_rows:
            n_net = round(max(10.0, float(lr["net_rate"] or 100.0) * ratio), 2)
            n_std = round(max(10.0, float(lr["std_rate"] or 100.0) * ratio), 2)
            conn.execute(
                "UPDATE production_lines SET net_rate = ?, std_rate = ? WHERE line_code = ?",
                (n_net, n_std, str(lr["line_code"])),
            )
            updated_lines.append(str(lr["line_code"]))

    old_avg = round(old_sum / len(linked), 2) if linked else round(old_base * old_peff, 2)
    new_avg = round(new_sum / len(linked), 2) if linked else round(new_base * new_peff, 2)
    delta_pct = round((ratio - 1.0) * 100.0, 2)

    append_audit(
        conn,
        actor=actor,
        action_type="更新工艺基准与三层节拍联动",
        target_obj=f"{pcode} ({proc.get('process_name', pcode)})",
        before_val=f"base={old_base}, eff={old_peff}",
        after_val=f"base={new_base}, eff={new_peff}, linked={updated_cnt}, lines={','.join(updated_lines)}, Δ={delta_pct:+.1f}%",
        approval_status="已生效",
        notes="三层公式：有效节拍 = 工艺基准 × 工艺系数 × 线效 × SKU成熟度",
    )
    _invalidate_plan(conn)
    updated_proc = dict(conn.execute("SELECT * FROM processes WHERE process_code = ?", (pcode,)).fetchone())
    return {
        "process": updated_proc,
        "updated_sku_line_count": updated_cnt,
        "updated_lines": updated_lines,
        "old_avg_rate": old_avg,
        "new_avg_rate": new_avg,
        "rate_delta_pct": delta_pct,
    }


def upsert_sku_line_rate(
    conn: sqlite3.Connection,
    *,
    sku_id: str,
    line_code: str,
    net_rate: float | None = None,
    eff_factor: float | None = None,
    sku_maturity_factor: float | None = None,
    manual_rate_override: bool | None = None,
    is_primary: bool | None = None,
    is_enabled: bool = True,
    actor: str = "工艺工程师",
) -> dict[str, Any]:
    """WP-13 + v15.2: 维护单个 (产线 × SKU) 三层节拍字段，支持成熟度联动与手工覆写开关。"""
    from backend.app.db.migrations import ensure_v15_2_industrial_schema

    ensure_config_center_schema(conn)
    ensure_v15_2_industrial_schema(conn)
    sid = str(sku_id or "").strip().upper()
    lc = str(line_code or "").strip().upper()
    if not sid or not lc:
        raise ValueError("sku_id 与 line_code 不能为空")
    sku_row = conn.execute("SELECT sku_id, sku_name, main_line, category FROM skus WHERE sku_id = ?", (sid,)).fetchone()
    if sku_row is None:
        raise ValueError(f"未找到 SKU：{sid}")
    line_row = conn.execute("SELECT line_code, line_name, net_rate, eff_ratio FROM production_lines WHERE line_code = ?", (lc,)).fetchone()
    if line_row is None:
        raise ValueError(f"未找到产线：{lc}")

    existing = conn.execute(
        """
        SELECT net_rate, eff_factor, is_primary, COALESCE(is_enabled, 1) AS is_enabled,
               COALESCE(process_code, '') AS process_code,
               COALESCE(sku_maturity_factor, 1.0) AS sku_maturity_factor,
               COALESCE(manual_rate_override, 0) AS manual_rate_override
        FROM sku_line_rates WHERE sku_id = ? AND line_code = ?
        """,
        (sid, lc),
    ).fetchone()

    pcode = str(existing["process_code"] or "") if existing else ""
    if not pcode and sku_row["category"]:
        prow = conn.execute("SELECT process_code FROM processes WHERE category = ? LIMIT 1", (str(sku_row["category"]),)).fetchone()
        if prow:
            pcode = str(prow["process_code"])
    proc_info = conn.execute("SELECT default_rate, COALESCE(process_eff_factor, 1.0) AS process_eff_factor FROM processes WHERE process_code = ?", (pcode,)).fetchone() if pcode else None
    proc_base = max(1.0, float(proc_info["default_rate"] or line_row["net_rate"] or 100.0)) if proc_info else max(1.0, float(line_row["net_rate"] or 100.0))
    proc_eff = max(0.1, float(proc_info["process_eff_factor"] or 1.0)) if proc_info else 1.0

    mat_val = round(float(sku_maturity_factor), 4) if sku_maturity_factor is not None else (float(existing["sku_maturity_factor"] or 1.0) if existing else 1.0)
    if not (0.25 <= mat_val <= 3.0):
        raise ValueError("SKU 成熟度系数须在 0.25~3.0 之间")
    override_int = int(bool(manual_rate_override)) if manual_rate_override is not None else (int(existing["manual_rate_override"] or 0) if existing else 0)

    line_base = max(1.0, float(line_row["net_rate"] or 100.0))
    if eff_factor is not None:
        eff_val = round(float(eff_factor), 3)
    elif existing is not None:
        eff_val = round(float(existing["eff_factor"] or 1.0), 3)
    elif net_rate is not None:
        eff_val = round(float(net_rate) / line_base, 3)
    else:
        eff_val = 1.0
    if not (0.1 <= eff_val <= 5.0):
        raise ValueError("效率系数 eff_factor 须在 0.1~5.0 之间")

    if sku_maturity_factor is not None and override_int == 0 and net_rate is None:
        rate_val = round(proc_base * proc_eff * eff_val * mat_val, 2)
    elif net_rate is not None:
        try:
            rate_val = round(float(net_rate), 2)
        except (TypeError, ValueError) as exc:
            raise ValueError("节拍 net_rate 必须为有效数值") from exc
    elif override_int == 0:
        rate_val = round(proc_base * proc_eff * eff_val * mat_val, 2)
    elif existing is not None:
        rate_val = round(float(existing["net_rate"]), 2)
    else:
        rate_val = round(proc_base * proc_eff * eff_val * mat_val, 2)

    if not (1.0 <= rate_val <= 100000.0):
        raise ValueError("独立节拍须在 1~100000 箱/h 之间")

    if is_primary is None:
        primary_int = int(existing["is_primary"]) if existing is not None else (1 if str(sku_row["main_line"] or "") == lc else 0)
    else:
        primary_int = 1 if bool(is_primary) else 0
    enabled_int = 1 if bool(is_enabled) else 0
    ts = now_iso()

    if primary_int == 1:
        conn.execute("UPDATE sku_line_rates SET is_primary = 0 WHERE sku_id = ? AND line_code != ?", (sid, lc))

    conn.execute(
        """
        INSERT INTO sku_line_rates
        (sku_id, line_code, net_rate, eff_factor, is_primary, is_enabled, process_code, sku_maturity_factor, manual_rate_override, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(sku_id, line_code) DO UPDATE SET
            net_rate=excluded.net_rate,
            eff_factor=excluded.eff_factor,
            is_primary=excluded.is_primary,
            is_enabled=excluded.is_enabled,
            process_code=excluded.process_code,
            sku_maturity_factor=excluded.sku_maturity_factor,
            manual_rate_override=excluded.manual_rate_override,
            updated_at=excluded.updated_at
        """,
        (sid, lc, rate_val, eff_val, primary_int, enabled_int, pcode, mat_val, override_int, ts),
    )
    if primary_int == 1 and table_exists(conn, "routing_operations"):
        std_r = round(rate_val / max(0.5, float(line_row["eff_ratio"] or 0.95)), 1)
        conn.execute(
            "UPDATE routing_operations SET std_rate = ? WHERE sku_id = ? AND line_code = ?",
            (std_r, sid, lc),
        )

    before_txt = (
        f"{existing['net_rate']}箱/h · 启用={bool(existing['is_enabled'])}"
        if existing is not None
        else "未配置"
    )
    append_audit(
        conn,
        actor=actor,
        action_type="维护SKU产线工艺节拍",
        target_obj=f"{lc} × {sid} ({sku_row['sku_name']})",
        before_val=before_txt,
        after_val=f"{rate_val}箱/h · 系数={eff_val} · {'主线' if primary_int else '替代线'} · {'启用' if enabled_int else '停用'}",
        approval_status="已生效",
        notes="WP-13 (产线×SKU) 节拍矩阵更新，排程与产能核算即时生效",
    )
    _invalidate_plan(conn)
    return {
        "sku_id": sid,
        "sku_name": str(sku_row["sku_name"]),
        "line_code": lc,
        "line_name": str(line_row["line_name"]),
        "net_rate": rate_val,
        "eff_factor": eff_val,
        "is_primary": primary_int,
        "is_enabled": enabled_int,
        "process_code": pcode,
        "sku_maturity_factor": mat_val,
        "manual_rate_override": override_int,
        "formula_rate": round(proc_base * proc_eff * eff_val * mat_val, 2),
        "updated_at": ts,
    }


# ============================================================================
# 3. 真实账实对账（ERP 库存台账 vs WMS 实盘快照；无虚构成人差异）
# ============================================================================

def _real_inventory_on_hand(conn: sqlite3.Connection) -> tuple[float, list[dict[str, Any]]]:
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT w.sku_id, COALESCE(s.sku_name, w.sku_id) AS sku_name,
                       ROUND(SUM(w.on_hand), 1) AS on_hand
                FROM warehouse_sku_stock w LEFT JOIN skus s ON s.sku_id = w.sku_id
                GROUP BY w.sku_id ORDER BY w.sku_id
                """
            ).fetchall()
        ]
        if rows:
            return round(sum(float(r["on_hand"] or 0.0) for r in rows), 1), rows
    except Exception as exc:
        _LOG.warning("_real_inventory_on_hand warehouse_sku_stock fallback: %s", exc)
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT sku_id, sku_name, on_hand FROM finished_goods_inventory ORDER BY sku_id"
        ).fetchall()
    ]
    return round(sum(float(r["on_hand"] or 0.0) for r in rows), 1), rows


def _recon_threshold(conn: sqlite3.Connection) -> tuple[float, bool]:
    from backend.app.services import planning_policy

    pol = planning_policy.get_shared_policy(conn)["policy"]
    return float(pol.get("recon_breaker_threshold_pct", 0.5) or 0.5), bool(pol.get("recon_breaker_enabled", True))


def compute_reconciliation(conn: sqlite3.Connection, recon_date: str | None = None) -> dict[str, Any]:
    """按真实台账计算：ERP 总账（三仓库存台账合计） vs WMS 独立实盘快照（如已回传，否则同账核对一致）。"""
    as_of = _as_of(conn)
    rd = (recon_date or as_of).isoformat()
    erp_qty, inv_rows = _real_inventory_on_hand(conn)
    wms_rows = []
    try:
        wms_rows = [dict(r) for r in conn.execute("SELECT sku_id, wms_qty FROM gov_wms_stock").fetchall()]
    except Exception:
        wms_rows = []
    sku_rows = len(inv_rows)
    if wms_rows:
        wms_qty = round(sum(float(r.get("wms_qty") or 0.0) for r in wms_rows), 1)
        source = "WMS 实盘快照"
    else:
        wms_qty = erp_qty
        source = "尚无独立 WMS 实盘回传，按同一库存台账核对一致"
    diff_qty = round(wms_qty - erp_qty, 3)
    diff_pct = round(abs(diff_qty) / erp_qty * 100.0, 4) if erp_qty else 0.0
    threshold, enabled = _recon_threshold(conn)
    tripped = enabled and diff_pct > threshold
    pending_quarantine = 0
    try:
        pending_quarantine = int(
            conn.execute("SELECT COUNT(*) AS c FROM gov_quarantine WHERE status = '待处置'").fetchone()["c"] or 0
        )
    except Exception as exc:
        _LOG.warning("compute_reconciliation pending_quarantine query failed: %s", exc)
    frozen = int(conn.execute("SELECT COUNT(*) AS c FROM work_orders WHERE is_frozen = 1").fetchone()["c"] or 0)
    status = "熔断" if tripped else "正常"
    note = (
        f"差异 {diff_pct:.2f}% 超过 {threshold:g}% 阈值，已熔断拦截下发（保护冻结工单 {frozen} 张）"
        if tripped
        else f"账实差异 {diff_pct:.2f}% 在 {threshold:g}% 阈值内（{source}；在库台账 {erp_qty:,.0f} 箱）"
    )
    return {
        "recon_date": rd,
        "erp_qty": erp_qty,
        "wms_qty": wms_qty,
        "diff_qty": diff_qty,
        "diff_pct": diff_pct,
        "sku_rows": sku_rows,
        "quarantined_rows": pending_quarantine,
        "breaker_threshold": threshold,
        "status": status,
        "frozen_orders": frozen,
        "note": note,
        "updated_at": now_iso(),
    }


def _as_of(conn: sqlite3.Connection) -> date:
    try:
        row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
        if row and row["as_of_date"]:
            return date.fromisoformat(str(row["as_of_date"])[:10])
    except Exception as exc:
        _LOG.warning("_as_of fallback to today: %s", exc)
    return date.today()


def save_reconciliation(conn: sqlite3.Connection, actor: str = "系统") -> dict[str, Any]:
    snap = compute_reconciliation(conn)
    cols = ["recon_date", "erp_qty", "wms_qty", "diff_qty", "diff_pct", "sku_rows", "quarantined_rows", "breaker_threshold", "status", "frozen_orders", "note", "updated_at"]
    vals = [snap.get(c) for c in cols]
    update_clause = ", ".join(f"{c} = excluded.{c}" for c in cols if c != "recon_date")
    conn.execute(
        f"INSERT INTO gov_recon_daily ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)}) "
        f"ON CONFLICT(recon_date) DO UPDATE SET {update_clause}",
        tuple(vals),
    )
    append_audit(
        conn, actor=actor, action_type="账实对账重算", target_obj=f"RECON-{snap['recon_date']}",
        before_val="", after_val=f"ERP {snap['erp_qty']:,.0f} 箱 / WMS {snap['wms_qty']:,.0f} 箱 / 差异 {snap['diff_pct']}%",
        approval_status="已生效", notes=snap["note"],
    )
    return snap


def get_reconciliation(conn: sqlite3.Connection) -> dict[str, Any]:
    today_snap = save_reconciliation(conn, actor="系统")
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT recon_date, erp_qty, wms_qty, diff_qty, diff_pct, sku_rows, quarantined_rows, breaker_threshold, status, frozen_orders, note "
            "FROM gov_recon_daily ORDER BY recon_date DESC LIMIT 14"
        ).fetchall()
    ]
    rows.reverse()
    today_row = rows[-1] if rows and rows[-1]["recon_date"] == today_snap["recon_date"] else today_snap
    breach = [r for r in rows if r["status"] == "熔断"]
    return {
        "today": today_row,
        "history": rows,
        "threshold_pct": today_snap["breaker_threshold"],
        "breach_days": len(breach),
        "last_breach_date": str(breach[-1]["recon_date"]) if breach else "",
        "max_diff_pct": round(max([float(r["diff_pct"] or 0.0) for r in rows], default=0.0), 4),
        "source_note": "对账基于真实库存台账；仅当存在独立 WMS 实盘快照时展示差异",
    }


# ============================================================================
# 4. 脏数据隔离区（与真实导入打通，支持在线修正回写）
# ============================================================================

def _parse_quarantine_item(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    raw = {}
    for key in ("raw_json", "raw_value"):
        txt = str(d.get(key) or "").strip()
        if txt and txt.startswith("{"):
            try:
                raw = json.loads(txt)
                break
            except Exception as exc:
                _LOG.warning("_parse_quarantine_item json parse failed: %s", exc)
    d["raw_fields"] = raw if isinstance(raw, dict) else {}
    d["case_kind"] = _case_kind(str(d.get("issue") or ""))
    d["fixable"] = bool(d["raw_fields"])
    return d


def _case_kind(issue: str) -> str:
    if "仓" in issue:
        return "warehouse"
    if "单位" in issue or "SKU" in issue and "未知" in issue:
        return "unit"
    if "重复" in issue:
        return "duplicate"
    if "日期" in issue:
        return "date"
    if "尖峰" in issue or "负值" in issue or "数值" in issue or "缺失" in issue:
        return "value"
    return "other"


def list_quarantine(conn: sqlite3.Connection, *, status: str | None = None) -> dict[str, Any]:
    ensure_config_center_schema(conn)
    where = ""
    params: tuple[Any, ...] = ()
    if status:
        where = "WHERE status = ?"
        params = (status,)
    rows = conn.execute(
        f"SELECT * FROM gov_quarantine {where} ORDER BY CASE status WHEN '待处置' THEN 0 ELSE 1 END, detected_at DESC, item_id ASC",
        params,
    ).fetchall()
    items = [_parse_quarantine_item(r) for r in rows]
    pending = [i for i in items if str(i.get("status")) == "待处置"]
    return {
        "items": items,
        "pending_count": len(pending),
        "pending_rows": sum(int(i.get("affected_rows") or 0) for i in pending),
        "resolved_count": len([i for i in items if str(i.get("status")) != "待处置"]),
        "source_note": "仅真实导入/同步校验发现的异常行会进入隔离区",
    }


def _norm_header(text: Any) -> str:
    return re.sub(r"[\s_\-()（）]+", "", str(text or "").strip().lower())


def _pick_from_raw(raw: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    norm = {_norm_header(k): v for k, v in (raw or {}).items()}
    for a in aliases:
        key = _norm_header(a)
        if key in norm and str(norm[key] or "").strip() != "":
            return norm[key]
    # 再按包含匹配
    for a in aliases:
        key = _norm_header(a)
        for nk, v in norm.items():
            if key and key in nk and str(v or "").strip() != "":
                return v
    return None


def _parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value if not isinstance(value, datetime_type()) else value.date()
    s = str(value).strip().split("T")[0].split(" ")[0].replace("/", "-").replace(".", "-")
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y-%m"):
        try:
            from datetime import datetime as _dt
            return _dt.strptime(s, fmt).date()
        except Exception:
            continue
    return None


def datetime_type():
    from datetime import datetime
    return datetime


def _parse_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    s = str(value).strip().replace(",", "").replace("，", "")
    if not s or s.startswith("="):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _apply_sales_row(
    conn: sqlite3.Connection,
    raw: dict[str, Any],
    *,
    batch_id: str,
    source_label: str,
    actor: str,
) -> dict[str, Any]:
    """对一行原始数据执行完整校验并落库 sales_history；失败抛 ValueError（带原因）。"""
    from backend.app.services import cleaning

    sku_raw = _pick_from_raw(raw, ("sku_id", "SKU", "sku", "商品编码", "货号", "品号", "产品编码", "商品"))
    week_raw = _pick_from_raw(raw, ("week_start", "周起始", "日期", "date", "销售日期", "出库日期", "周次", "week"))
    qty_raw = _pick_from_raw(raw, ("actual_qty", "raw_qty", "销量", "实际销量", "数量", "销售数量", "qty", "quantity", "sales_qty"))
    unit_raw = _pick_from_raw(raw, ("unit", "单位", "计量单位"))
    wh_raw = _pick_from_raw(raw, ("warehouse_code", "仓库编码", "仓库", "仓码", "库位", "仓库代码", "warehouse"))
    sku_id = str(sku_raw or "").strip().upper()
    if not sku_id:
        raise ValueError("缺少 SKU 编码")
    sku = conn.execute("SELECT sku_id, sku_name, category, main_channel, unit FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    if sku is None:
        raise ValueError(f"未知 SKU「{sku_id}」：主数据未登记")
    week_text = str(week_raw or "").strip()
    if not week_text:
        raise ValueError("缺少周起始/日期")
    dt = _parse_date(week_raw)
    if dt is None:
        raise ValueError(f"日期格式非法「{week_text}」")
    qty = _parse_number(qty_raw)
    if qty is None:
        raise ValueError("销量缺失或非数值")
    if qty < 0:
        raise ValueError(f"销量为负值 {qty:g}：退货冲减须走红冲流程")
    if qty > 100000.0:
        raise ValueError(f"极端尖峰：销量 {qty:,.0f} 超过单周合理上限 100,000")
    unit = str(unit_raw or "").strip() or str(sku["unit"] or "箱")
    base_qty = to_base_qty(conn, sku_id, qty, unit)
    if not (0.0 <= base_qty <= 100000.0):
        raise ValueError(f"折算后销量 {base_qty:,.0f} 超出合理范围")
    if wh_raw is not None or any(_norm_header(k) in ("warehousecode", "仓库编码", "仓库", "仓码", "库位", "warehouse") for k in raw):
        wh = str(wh_raw or "").strip().upper()
        if not wh:
            raise ValueError("缺仓库码（无法归属库位）")
        if conn.execute("SELECT 1 FROM warehouses WHERE warehouse_code = ?", (wh,)).fetchone() is None:
            raise ValueError(f"仓库码「{wh}」不存在")
    channel = str(_pick_from_raw(raw, ("channel", "渠道", "销售渠道", "平台")) or "").strip() or str(sku["main_channel"] or "默认渠道")
    wk = (dt - timedelta(days=dt.weekday())).isoformat()
    wk_end_dt = _parse_date(_pick_from_raw(raw, ("week_end", "周结束")))
    wk_end = (wk_end_dt or (date.fromisoformat(wk) + timedelta(days=6))).isoformat()
    stock_raw = _parse_number(_pick_from_raw(raw, ("stockout_days", "断货天数", "缺货天数")))
    stockout_days = max(0, min(7, int(stock_raw))) if stock_raw is not None else 0
    order_qty = _parse_number(_pick_from_raw(raw, ("order_qty", "订单量", "订单数量")))
    if order_qty is None or order_qty < 0:
        order_qty = base_qty
    unc = cleaning.restored_demand_qty(base_qty, stockout_days)
    quality = "断货零销量" if stockout_days >= 5 and base_qty == 0 else "正常"
    note = str(_pick_from_raw(raw, ("anomaly_note", "备注", "异常说明")) or "") or f"企业表格导入({batch_id})"
    existing = conn.execute(
        "SELECT id FROM sales_history WHERE sku_id = ? AND week_start = ? AND channel = ? AND is_duplicate = '否' ORDER BY id LIMIT 1",
        (sku_id, wk, channel),
    ).fetchone()
    if existing is not None:
        rid = int(existing["id"])
        conn.execute(
            """
            UPDATE sales_history
            SET week_end=?, sku_name=?, category=?, order_qty=?, raw_qty=?, clean_adj=0.0,
                actual_qty=?, stockout_days=?, quality_flag=?, anomaly_note=?,
                uncensored_qty=?, clean_batch_id=?
            WHERE id=?
            """,
            (wk_end, str(sku["sku_name"] or sku_id), str(sku["category"] or "通用"), round(order_qty, 2), base_qty, base_qty,
             stockout_days, quality, note, unc, batch_id, rid),
        )
        mode = "updated"
    else:
        cur = conn.execute(
            """
            INSERT INTO sales_history
            (week_start, week_end, sku_id, sku_name, category, channel, order_qty,
             raw_qty, clean_adj, actual_qty, stockout_days, is_duplicate, quality_flag,
             anomaly_note, uncensored_qty, clean_batch_id)
            VALUES (?,?,?,?,?,?,?,?,0.0,?,?,'否',?,?,?,?)
            """,
            (wk, wk_end, sku_id, str(sku["sku_name"] or sku_id), str(sku["category"] or "通用"), channel,
             round(order_qty, 2), base_qty, base_qty, stockout_days, quality, note, unc, batch_id),
        )
        rid = int(cur.lastrowid)
        mode = "inserted"
    return {
        "id": rid, "mode": mode, "sku_id": sku_id, "week_start": wk, "channel": channel,
        "qty_base": base_qty, "original_qty": qty, "unit": unit,
    }


def fix_quarantine_item(
    conn: sqlite3.Connection,
    *,
    item_id: str,
    fields: dict[str, Any] | None = None,
    actor: str = "数据管理员",
) -> dict[str, Any]:
    """在线修正隔离区异常行并回写主表；校验通过才写库并将隔离行标记已修正。"""
    ensure_config_center_schema(conn)
    row = conn.execute("SELECT * FROM gov_quarantine WHERE item_id = ?", (item_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到隔离条目 {item_id}")
    if str(row["status"]) != "待处置":
        raise ValueError(f"隔离条目 {item_id} 已处置（{row['status']}），无需重复修正")
    parsed = _parse_quarantine_item(row)
    raw: dict[str, Any] = dict(parsed.get("raw_fields") or {})
    if not raw:
        # 兼容旧记录：尝试从 entity/raw_value 解析部分字段
        raw = {
            "商品编码": str(row["entity"] or "").split("·")[-1].strip(),
            "销量": str(row["raw_value"] or ""),
        }
    for k, v in (fields or {}).items():
        if v is not None and str(v).strip() != "":
            # 支持中英文别名覆盖：根据别名族替换原键
            raw[_canonical_field_name(k)] = v
    # 若前端直接给标准字段，映射回可识别列名
    if fields:
        alias_map = {
            "sku_id": "SKU", "week_start": "周起始", "actual_qty": "销量", "qty": "销量",
            "channel": "渠道", "unit": "单位", "warehouse_code": "仓库编码", "stockout_days": "断货天数",
        }
        for k, v in fields.items():
            if k in alias_map and v is not None and str(v).strip() != "":
                raw[alias_map[k]] = v
    batch_id = str(row["batch_ref"] or f"FIX-{_as_of(conn).strftime('%Y%m%d')}")
    try:
        applied = _apply_sales_row(conn, raw, batch_id=batch_id, source_label="隔离区修正", actor=actor)
    except ValueError as exc:
        append_audit(
            conn, actor=actor, action_type="隔离区修正确认", target_obj=item_id,
            before_val="待处置", after_val=f"校验未通过：{exc}"[:220], approval_status="校验未通过",
            notes="修正内容未写库，隔离行保持待处置",
        )
        raise
    conn.execute(
        "UPDATE gov_quarantine SET status='已修正', resolved_at=?, fixed_json=?, resolved_by=? WHERE item_id=?",
        (now_iso(), json.dumps({"raw": raw, "applied": applied}, ensure_ascii=False), actor, item_id),
    )
    append_audit(
        conn, actor=actor, action_type="隔离区修正回写", target_obj=item_id,
        before_val=str(row["issue"])[:120], after_val=f"{applied['sku_id']} {applied['week_start']} {applied['qty_base']:,.1f}（{applied['mode']}）",
        approval_status="已修正", notes=f"异常行修正后已真实写入 sales_history；批次 {batch_id}",
    )
    bump_write_version(conn)
    return {
        "item_id": item_id, "status": "已修正", "message": f"{item_id} 已修正并写回销量数据",
        "applied": applied,
    }


def _canonical_field_name(key: str) -> str:
    mapping = {
        "sku": "SKU", "sku_id": "SKU", "商品编码": "SKU",
        "date": "日期", "week_start": "周起始", "日期": "日期",
        "qty": "销量", "actual_qty": "销量", "数量": "销量",
        "unit": "单位", "channel": "渠道", "warehouse": "仓库编码", "warehouse_code": "仓库编码",
    }
    return mapping.get(str(key), str(key))


def ignore_quarantine_item(conn: sqlite3.Connection, item_id: str, actor: str = "数据管理员") -> dict[str, Any]:
    ensure_config_center_schema(conn)
    row = conn.execute("SELECT * FROM gov_quarantine WHERE item_id = ?", (item_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到隔离条目 {item_id}")
    next_status = "已忽略" if str(row["status"]) == "待处置" else str(row["status"])
    conn.execute(
        "UPDATE gov_quarantine SET status=?, resolved_at=?, resolved_by=? WHERE item_id=?",
        (next_status, now_iso(), actor, item_id),
    )
    append_audit(conn, actor=actor, action_type="隔离区忽略异常", target_obj=item_id, before_val=str(row["status"]), after_val=next_status, approval_status="已生效", notes=str(row["issue"])[:200])
    return {"item_id": item_id, "status": next_status, "message": f"{item_id} 已忽略（不写入主表）"}


# ============================================================================
# 5. 统一变更单（真实 Diff / 批准生效 / 驳回不生效 / 快照回滚）
# ============================================================================

def _next_cr_no(conn: sqlite3.Connection) -> str:
    as_of = _as_of(conn).strftime("%Y%m%d")
    prefix = f"CR-{as_of}-"
    n = int(conn.execute("SELECT COUNT(*) AS c FROM gov_change_requests WHERE cr_no LIKE ?", (f"{prefix}%",)).fetchone()["c"] or 0) + 1
    while conn.execute("SELECT 1 FROM gov_change_requests WHERE cr_no = ?", (f"{prefix}{n:02d}",)).fetchone():
        n += 1
    return f"{prefix}{n:02d}"


def policy_diff(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    from backend.app.services import planning_policy

    labels: dict[str, tuple[str, str]] = {}
    for gr in planning_policy.POLICY_GROUPS:
        for f in gr.get("fields", []):
            labels[str(f["key"])] = (str(f.get("label") or f["key"]), str(f.get("unit") or ""))
    out: list[dict[str, Any]] = []
    for k in sorted(set(before.keys()) | set(after.keys())):
        if k in ("template_code", "template_name", "updated_at", "updated_by"):
            continue
        if before.get(k) != after.get(k):
            label, unit = labels.get(k, (k, ""))
            out.append({
                "key": k,
                "label": label,
                "unit": unit,
                "before": before.get(k),
                "after": after.get(k),
                "text": f"{label}: {before.get(k)} → {after.get(k)}{(' ' + unit) if unit else ''}",
            })
    return out


def create_config_change_request(
    conn: sqlite3.Connection,
    *,
    kind: str = "policy",
    patch: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    scenario: str = "",
    scope: str = "",
    actor: str = "计划经理",
    note: str = "",
    kpi_preview: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """创建统一变更单：立即计算变更前/后与逐字段 Diff，待审批期间不修改任何生产配置。"""
    ensure_config_center_schema(conn)
    from backend.app.services import planning_policy

    kind = str(kind or "policy").strip()
    if kind == "policy":
        cur = planning_policy.get_shared_policy(conn)["policy"]
        desired = planning_policy._coerce_policy_patch(cur, dict(patch or {}))
        diff = policy_diff(cur, desired)
        if not diff:
            raise ValueError("没有检测到任何规则差异，无需生成变更单")
        before = {d["key"]: d["before"] for d in diff}
        after = {d["key"]: d["after"] for d in diff}
        scenario = scenario or f"计划规则变更（{len(diff)} 项）"
        scope = scope or "计划与排程规则（单一来源）"
    elif kind == "aps_move":
        p = dict(payload or {})
        mo_id = str(p.get("mo_id") or "").strip()
        if not mo_id:
            raise ValueError("排程变更单须提供工单号 mo_id")
        wo = conn.execute("SELECT * FROM work_orders WHERE mo_id = ?", (mo_id,)).fetchone()
        if wo is None:
            raise ValueError(f"未找到工单 {mo_id}")
        sched_row = None
        try:
            sched_row = conn.execute("SELECT item_json FROM active_aps_schedule WHERE mo_id = ? LIMIT 1", (mo_id,)).fetchone()
        except Exception:
            sched_row = None
        cur_start = ""
        if sched_row is not None:
            try:
                cur_start = str(json.loads(str(sched_row["item_json"] or "{}")).get("start_date") or "")
            except Exception:
                cur_start = ""
        if not cur_start:
            cur_start = str(wo["pinned_start_date"] or wo["due_date"] or "")
        before = {
            "mo_id": mo_id, "line_code": str(wo["line_code"]), "start_date": cur_start,
            "due_date": str(wo["due_date"]), "priority": str(wo["priority"]),
        }
        after = {
            "mo_id": mo_id,
            "line_code": str(p.get("new_line_code") or before["line_code"]),
            "start_date": str(p.get("new_start_date") or p.get("target_start_date") or before["start_date"]),
            "due_date": str(p.get("new_due_date") or before["due_date"]),
            "priority": str(p.get("new_priority") or before["priority"]),
        }
        diff = [
            {"key": k, "label": {"line_code": "产线", "start_date": "开工日", "due_date": "交期", "priority": "优先级"}.get(k, k), "unit": "", "before": before[k], "after": after[k], "text": f"{k}: {before[k]} → {after[k]}"}
            for k in ("line_code", "start_date", "due_date", "priority") if before[k] != after[k]
        ]
        if not diff:
            raise ValueError("排程前后无任何变化，无需生成变更单")
        p["target_start_date"] = after["start_date"]
        payload = p
        scenario = scenario or f"排程变更（工单 {mo_id}）"
        scope = scope or f"工单 {mo_id}"
    else:
        raise ValueError(f"不支持的变更单类型：{kind}")
    cr_no = _next_cr_no(conn)
    conn.execute(
        """
        INSERT INTO gov_change_requests
        (cr_no, created_at, scenario, scope, kpi_preview_json, status, actor, note,
         kind, before_json, after_json, diff_json, payload_json, decided_by, decided_at, snapshot_id)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'','','')
        """,
        (
            cr_no, now_iso(), scenario, scope, json.dumps(kpi_preview or {}, ensure_ascii=False),
            "待审批", actor, note, kind,
            json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False),
            json.dumps(diff, ensure_ascii=False), json.dumps(patch if kind == "policy" else payload or {}, ensure_ascii=False),
        ),
    )
    append_audit(
        conn, actor=actor, action_type="提交统一变更单", target_obj=cr_no,
        before_val=f"{len(diff)} 项差异待审批", after_val=scenario, approval_status="待审批", notes=note or scope,
    )
    return get_change_request(conn, cr_no)


def _hydrate_cr(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    for src, dest, default in (
        ("kpi_preview_json", "kpi_preview", {}),
        ("before_json", "before", {}),
        ("after_json", "after", {}),
        ("diff_json", "diff", []),
        ("payload_json", "payload", {}),
    ):
        raw = d.pop(src, None)
        try:
            d[dest] = json.loads(str(raw or "null")) if raw not in (None, "") else default
        except Exception:
            d[dest] = default
    if not isinstance(d.get("diff"), list):
        d["diff"] = []
    if not isinstance(d.get("before"), dict):
        d["before"] = {}
    if not isinstance(d.get("after"), dict):
        d["after"] = {}
    if not isinstance(d.get("payload"), dict):
        d["payload"] = {}
    return d


def get_change_request(conn: sqlite3.Connection, cr_no: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM gov_change_requests WHERE cr_no = ?", (cr_no,)).fetchone()
    if row is None:
        raise ValueError(f"未找到变更单 {cr_no}")
    return _hydrate_cr(row)


def list_change_requests(conn: sqlite3.Connection, limit: int = 30) -> dict[str, Any]:
    ensure_config_center_schema(conn)
    rows = conn.execute(
        "SELECT * FROM gov_change_requests ORDER BY created_at DESC, cr_no DESC LIMIT ?", (limit,)
    ).fetchall()
    items = [_hydrate_cr(r) for r in rows]
    return {
        "items": items,
        "pending_count": len([i for i in items if i.get("status") == "待审批"]),
    }


def approve_change_request(conn: sqlite3.Connection, cr_no: str, actor: str = "企业管理员") -> dict[str, Any]:
    """批准变更单：先拍配置快照，再应用到唯一权威存储/排程；驳回不生效。"""
    ensure_config_center_schema(conn)
    from backend.app.services import planning_policy, snapshots

    row = conn.execute("SELECT * FROM gov_change_requests WHERE cr_no = ?", (cr_no,)).fetchone()
    if row is None:
        raise ValueError(f"未找到变更单 {cr_no}")
    if str(row["status"]) != "待审批":
        raise ValueError(f"变更单 {cr_no} 当前状态为「{row['status']}」，不可重复审批")
    cr = _hydrate_cr(row)
    kind = str(cr.get("kind") or "policy")
    snap_id = ""
    applied_note = ""
    if kind == "policy":
        if not cr.get("payload"):
            raise ValueError(f"变更单 {cr_no} 为历史留痕记录，缺少可执行配置差异，无法批准生效")
        snap_id = snapshots.create_snapshot(
            conn, domain="config",
            action_label=f"批准变更单 {cr_no}：{cr['scenario']}",
            target_ref=cr_no, actor=actor,
        )
        patch = dict(cr.get("payload") or {})
        planning_policy.update_shared_policy(conn, patch=patch, actor=actor)
        applied_note = f"已应用 {len(cr.get('diff') or [])} 项规则差异"
    elif kind == "aps_move":
        p = dict(cr.get("payload") or {})
        # 通过既有拖拽/移动闭环执行，内部会自动生成 plan_bundle 快照
        from backend.app.services import aps_closed_loop

        res = aps_closed_loop.drag_move_work_order(
            conn,
            mo_id=str(p.get("mo_id")),
            target_line_code=str(p.get("new_line_code") or cr["before"].get("line_code")),
            target_start_date=str(p.get("target_start_date") or cr["before"].get("start_date") or ""),
            target_due_date=p.get("new_due_date"),
            actor=actor,
        )
        snap_id = str(res.get("snapshot_id") or "")
        applied_note = f"已执行排程变更（工单 {p.get('mo_id')}）"
    ts = now_iso()
    conn.execute(
        "UPDATE gov_change_requests SET status='已批准', decided_by=?, decided_at=?, snapshot_id=? WHERE cr_no=?",
        (actor, ts, snap_id, cr_no),
    )
    append_audit(
        conn, actor=actor, action_type="批准统一变更单", target_obj=cr_no,
        before_val="待审批", after_val=f"已批准生效；{applied_note}" + (f"；快照 {snap_id}" if snap_id else ""),
        approval_status="已生效", notes=cr["scenario"],
    )
    out = get_change_request(conn, cr_no)
    out["applied_note"] = applied_note
    return out


def reject_change_request(conn: sqlite3.Connection, cr_no: str, actor: str = "企业管理员", reason: str = "") -> dict[str, Any]:
    ensure_config_center_schema(conn)
    row = conn.execute("SELECT * FROM gov_change_requests WHERE cr_no = ?", (cr_no,)).fetchone()
    if row is None:
        raise ValueError(f"未找到变更单 {cr_no}")
    if str(row["status"]) != "待审批":
        raise ValueError(f"变更单 {cr_no} 当前状态为「{row['status']}」，不可重复审批")
    conn.execute(
        "UPDATE gov_change_requests SET status='已驳回', decided_by=?, decided_at=? WHERE cr_no=?",
        (actor, now_iso(), cr_no),
    )
    append_audit(
        conn, actor=actor, action_type="驳回统一变更单", target_obj=cr_no,
        before_val="待审批", after_val="已驳回（配置未变更）", approval_status="已驳回", notes=reason or str(row["note"] or ""),
    )
    return get_change_request(conn, cr_no)


# ============================================================================
# 6. 配置中心聚合 bootstrap
# ============================================================================

def get_config_center_bootstrap(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_config_center_schema(conn)
    from backend.app.services import core_loop, planning_policy

    as_of = _as_of(conn).isoformat()
    shared = planning_policy.get_shared_policy(conn)
    ent = conn.execute("SELECT * FROM enterprise_config WHERE id = 1").fetchone()
    core_cfg = core_loop.get_core_config(conn)
    units = list_sku_units(conn)
    master = get_master_data(conn)
    quarantine = list_quarantine(conn)
    crs = list_change_requests(conn, limit=30)
    snapshots = []
    try:
        from backend.app.services import snapshots as snap_service
        snapshots = snap_service.list_snapshots(conn, limit=20)
    except Exception:
        snapshots = []
    data_sources = [dict(r) for r in conn.execute("SELECT * FROM data_sources ORDER BY source_name").fetchall()]
    io_configs = [dict(r) for r in conn.execute("SELECT * FROM io_configs ORDER BY io_type, config_name").fetchall()]
    factories = master["factories"]
    models = []
    try:
        models = [dict(r) for r in conn.execute("SELECT * FROM model_pool ORDER BY COALESCE(backtest_wape, 999)").fetchall()]
    except Exception:
        models = []
    audit_logs = []
    try:
        audit_logs = [
            dict(r) for r in conn.execute(
                "SELECT id, logged_at, actor, action_type, target_obj, before_val, after_val, approval_status, notes "
                "FROM audit_logs ORDER BY logged_at DESC, id DESC LIMIT 30"
            ).fetchall()
        ]
    except Exception:
        audit_logs = []
    rate_matrix = get_sku_line_rate_matrix(conn)
    return {
        "as_of": as_of,
        "enterprise": dict(ent) if ent else {},
        "rules": {
            "policy": shared["policy"],
            "groups": shared["groups"],
            "active_template": shared.get("active_template"),
            "preset": (shared.get("templates") or [{}])[0],
            "updated_by": shared.get("updated_by"),
            "updated_at": shared.get("updated_at"),
            "single_source": "planning_policies（唯一权威存储）",
        },
        "master": master,
        "units": units,
        "routes": core_cfg.get("routes") or [],
        "processes": rate_matrix["processes"],
        "process_line_compat": rate_matrix["process_line_compat"],
        "line_rates": rate_matrix["sku_line_rates"],
        "line_rates_summary": rate_matrix["summary"],
        "boms": core_cfg.get("boms") or [],
        "analog_map": core_cfg.get("analog_map") or [],
        "customer_rules": core_cfg.get("customer_shelf_life_rules") or [],
        "skus": core_cfg.get("skus") or [],
        "materials": core_cfg.get("materials") or [],
        "warehouses": core_cfg.get("warehouses") or [],
        "asymmetric_changeover": sorted(
            core_cfg.get("asymmetric_changeover") or [],
            key=lambda r: (
                _natural_line_key(r.get("line_code")),
                str(r.get("from_tag") or ""),
                str(r.get("to_tag") or ""),
            ),
        ),
        "quarantine": quarantine,
        "change_requests": crs,
        "snapshots": {
            "items": snapshots,
            "rollbackable": len([s for s in snapshots if s.get("status") == "可回滚"]),
        },
        "reconciliation": get_reconciliation(conn),
        "data_sources": data_sources,
        "io_configs": io_configs,
        "factories": factories,
        "models": models,
        "audit_logs": audit_logs,
    }
