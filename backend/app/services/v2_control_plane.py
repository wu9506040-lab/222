"""SCM v2 控制面版本化配置服务（cfg_control_plane_versions）。"""
from __future__ import annotations

import json
import logging
from typing import Any

from backend.app.db.connection import now_iso
from backend.app.services.v2_schema import (
    CONTROL_PLANE_DOMAINS,
    dump_json_text,
    ensure_v2_control_plane_schema,
    parse_json_value,
)
from backend.app.services.v2_time import today_utc8_iso, validate_iso_date

logger = logging.getLogger(__name__)

_CP_COLUMNS = (
    "id, tenant_id, config_domain, version_no, status, effective_from, payload_json, "
    "change_summary, created_by, approved_by, created_at, activated_at"
)
_DEFAULT_PAGE_LIMIT = 500
_VERSION_RETRY_LIMIT = 5


class ControlPlaneError(ValueError):
    pass


def _is_unique_conflict(exc: Exception) -> bool:
    name = exc.__class__.__name__.lower()
    text = str(exc).lower()
    return (
        "integrityerror" in name
        or "unique" in text
        or "duplicate" in text
        or "unique constraint" in text
    )


def _rollback_after_conflict(conn: Any) -> None:
    rollback = getattr(conn, "rollback", None)
    if callable(rollback):
        try:
            rollback()
        except Exception as exc:  # noqa: BLE001
            logger.debug("control-plane retry rollback skipped: %s", exc)


def _clamp_limit(limit: int | None) -> int:
    value = _DEFAULT_PAGE_LIMIT if limit is None else int(limit)
    if value <= 0 or value > 2000:
        raise ControlPlaneError("limit 必须在 1..2000 之间")
    return value


def _row_to_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["payload_json"] = parse_json_value(d.get("payload_json"), {})
    return d


def list_control_plane_versions(
    conn: Any,
    tenant_id: str,
    *,
    config_domain: str | None = None,
    status: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    ensure_v2_control_plane_schema(conn)
    page_limit = _clamp_limit(limit)
    sql = f"SELECT {_CP_COLUMNS} FROM cfg_control_plane_versions WHERE tenant_id = ?"
    params: list[Any] = [str(tenant_id)]
    if config_domain:
        if config_domain not in CONTROL_PLANE_DOMAINS:
            raise ControlPlaneError(f"非法 config_domain: {config_domain}")
        sql += " AND config_domain = ?"
        params.append(config_domain)
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY config_domain ASC, version_no DESC LIMIT ?"
    params.append(page_limit)
    return [_row_to_dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def get_control_plane_version(
    conn: Any, tenant_id: str, config_domain: str, version_no: int
) -> dict[str, Any] | None:
    ensure_v2_control_plane_schema(conn)
    row = conn.execute(
        f"SELECT {_CP_COLUMNS} FROM cfg_control_plane_versions "
        "WHERE tenant_id = ? AND config_domain = ? AND version_no = ? LIMIT 1",
        (str(tenant_id), str(config_domain), int(version_no)),
    ).fetchone()
    return _row_to_dict(row) if row else None


def get_active_control_plane(
    conn: Any,
    tenant_id: str,
    config_domain: str,
    *,
    effective_on: str | None = None,
) -> dict[str, Any] | None:
    """取指定域在 effective_on 当日已生效（ACTIVE 且 effective_from<=日期）的最新版本。"""
    ensure_v2_control_plane_schema(conn)
    if config_domain not in CONTROL_PLANE_DOMAINS:
        raise ControlPlaneError(f"非法 config_domain: {config_domain}")
    effective_date = validate_iso_date(effective_on, "effective_on")
    sql = (
        f"SELECT {_CP_COLUMNS} FROM cfg_control_plane_versions "
        "WHERE tenant_id = ? AND config_domain = ? AND status = 'ACTIVE'"
    )
    params: list[Any] = [str(tenant_id), str(config_domain)]
    if effective_date:
        sql += " AND effective_from <= ?"
        params.append(effective_date)
    sql += " ORDER BY effective_from DESC, version_no DESC LIMIT 1"
    row = conn.execute(sql, tuple(params)).fetchone()
    return _row_to_dict(row) if row else None


def create_control_plane_version(
    conn: Any,
    tenant_id: str,
    config_domain: str,
    payload: dict[str, Any],
    *,
    version_no: int | None = None,
    effective_from: str | None = None,
    status: str = "DRAFT",
    change_summary: str = "",
    created_by: str = "system",
) -> dict[str, Any]:
    ensure_v2_control_plane_schema(conn)
    if config_domain not in CONTROL_PLANE_DOMAINS:
        raise ControlPlaneError(f"非法 config_domain: {config_domain}")
    if status not in ("DRAFT", "ACTIVE", "ARCHIVED"):
        raise ControlPlaneError(f"非法 status: {status}")
    if not isinstance(payload, dict):
        raise ControlPlaneError("payload 必须为 JSON 对象")
    if effective_from is not None:
        resolved_effective_from = str(validate_iso_date(effective_from, "effective_from"))[:10]
    else:
        resolved_effective_from = today_utc8_iso()
    ts = now_iso()
    auto_version = version_no is None
    attempts = _VERSION_RETRY_LIMIT if auto_version else 1
    last_conflict: Exception | None = None
    for _attempt in range(max(1, attempts)):
        if auto_version:
            row = conn.execute(
                "SELECT COALESCE(MAX(version_no), 0) AS m FROM cfg_control_plane_versions "
                "WHERE tenant_id = ? AND config_domain = ?",
                (str(tenant_id), config_domain),
            ).fetchone()
            candidate_version = int(row["m"] if row and row["m"] is not None else 0) + 1
        else:
            candidate_version = int(version_no)
        exists = conn.execute(
            "SELECT 1 FROM cfg_control_plane_versions WHERE tenant_id = ? AND config_domain = ? AND version_no = ?",
            (str(tenant_id), config_domain, candidate_version),
        ).fetchone()
        if exists:
            if auto_version:
                # 并发写入者刚抢占该版本号：有限重试，重算 MAX+1。
                continue
            raise ControlPlaneError(f"{config_domain} v{candidate_version} 已存在")
        try:
            conn.execute(
                """
                INSERT INTO cfg_control_plane_versions
                (tenant_id, config_domain, version_no, status, effective_from, payload_json, change_summary,
                 created_by, approved_by, created_at, activated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(tenant_id),
                    config_domain,
                    candidate_version,
                    status,
                    resolved_effective_from,
                    dump_json_text(payload),
                    change_summary,
                    created_by,
                    created_by if status == "ACTIVE" else None,
                    ts,
                    ts if status == "ACTIVE" else None,
                ),
            )
        except Exception as exc:  # noqa: BLE001
            if not _is_unique_conflict(exc):
                raise
            last_conflict = exc
            _rollback_after_conflict(conn)
            if not auto_version:
                raise ControlPlaneError(f"{config_domain} v{candidate_version} 已存在（并发写入冲突）") from exc
            continue
        if status == "ACTIVE":
            conn.execute(
                "UPDATE cfg_control_plane_versions SET status = 'ARCHIVED' "
                "WHERE tenant_id = ? AND config_domain = ? AND version_no != ? AND status = 'ACTIVE'",
                (str(tenant_id), config_domain, candidate_version),
            )
        return get_control_plane_version(conn, tenant_id, config_domain, candidate_version) or {}
    raise ControlPlaneError(
        f"{config_domain} 版本号并发冲突，重试 {attempts} 次仍失败，请稍后重试"
    ) from last_conflict


def activate_control_plane_version(
    conn: Any,
    tenant_id: str,
    config_domain: str,
    version_no: int,
    *,
    approved_by: str = "planner",
) -> dict[str, Any]:
    ensure_v2_control_plane_schema(conn)
    row = get_control_plane_version(conn, tenant_id, config_domain, version_no)
    if not row:
        raise ControlPlaneError(f"版本不存在: {config_domain} v{version_no}")
    ts = now_iso()
    conn.execute(
        "UPDATE cfg_control_plane_versions SET status = 'ARCHIVED' "
        "WHERE tenant_id = ? AND config_domain = ? AND status = 'ACTIVE' AND version_no != ?",
        (str(tenant_id), config_domain, int(version_no)),
    )
    conn.execute(
        "UPDATE cfg_control_plane_versions SET status = 'ACTIVE', approved_by = ?, activated_at = ? "
        "WHERE tenant_id = ? AND config_domain = ? AND version_no = ?",
        (approved_by, ts, str(tenant_id), config_domain, int(version_no)),
    )
    return get_control_plane_version(conn, tenant_id, config_domain, version_no) or {}


def get_planning_mode(
    conn: Any,
    tenant_id: str,
    *,
    item_code: str | None = None,
    effective_on: str | None = None,
) -> dict[str, Any]:
    """读取生效 PLANNING_MODE 并解析指定 SKU 的 MTS/MTO 模式。"""
    row = get_active_control_plane(conn, tenant_id, "PLANNING_MODE", effective_on=effective_on)
    payload = (row or {}).get("payload_json") or {}
    default_mode = str(payload.get("default_plan_mode") or "MTS").upper()
    overrides = dict(payload.get("sku_overrides") or {})
    mode = str(overrides.get(item_code, default_mode)).upper() if item_code else default_mode
    return {
        "version_no": (row or {}).get("version_no"),
        "effective_from": (row or {}).get("effective_from"),
        "default_plan_mode": default_mode,
        "sku_overrides": overrides,
        "item_code": item_code,
        "plan_mode": mode,
        "forecast_weight": 0 if mode == "MTO" else 1,
    }


def get_constraints_5m1e(
    conn: Any, tenant_id: str, *, effective_on: str | None = None
) -> dict[str, Any]:
    row = get_active_control_plane(conn, tenant_id, "CONSTRAINTS_5M1E", effective_on=effective_on)
    return dict((row or {}).get("payload_json") or {})


def get_lines(conn: Any, tenant_id: str, *, effective_on: str | None = None) -> list[dict[str, Any]]:
    row = get_active_control_plane(conn, tenant_id, "LINES", effective_on=effective_on)
    payload = (row or {}).get("payload_json") or {}
    return list(payload.get("lines") or [])


def get_shifts_calendar(
    conn: Any, tenant_id: str, *, effective_on: str | None = None
) -> dict[str, Any]:
    row = get_active_control_plane(conn, tenant_id, "SHIFTS_CALENDAR", effective_on=effective_on)
    return dict((row or {}).get("payload_json") or {})


def seed_control_plane_rows(conn: Any, rows: list[dict[str, Any]]) -> int:
    """显式导入控制面配置行（P0-3 fixture / 初始化脚本使用；生产 API 不自动调用）。"""
    ensure_v2_control_plane_schema(conn)
    count = 0
    for row in rows:
        exists = conn.execute(
            "SELECT 1 FROM cfg_control_plane_versions WHERE tenant_id = ? AND config_domain = ? AND version_no = ?",
            (str(row["tenant_id"]), str(row["config_domain"]), int(row["version_no"])),
        ).fetchone()
        if exists:
            continue
        payload = row.get("payload_json")
        conn.execute(
            """
            INSERT INTO cfg_control_plane_versions
            (tenant_id, config_domain, version_no, status, effective_from, payload_json, change_summary,
             created_by, approved_by, created_at, activated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(row["tenant_id"]),
                str(row["config_domain"]),
                int(row["version_no"]),
                str(row.get("status") or "DRAFT"),
                str(row.get("effective_from") or today_utc8_iso())[:10],
                dump_json_text(payload if payload is not None else row.get("payload") or {}),
                str(row.get("change_summary") or ""),
                str(row.get("created_by") or "seed"),
                row.get("approved_by"),
                str(row.get("created_at") or now_iso()),
                row.get("activated_at"),
            ),
        )
        count += 1
    return count
