"""外部连接器 Outbox 发件箱存储原语（低耦合底座模块，消除 connectors <-> sop 互引）。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import Any

from backend.app.db.connection import now_iso

DEFAULT_CONNECTORS: list[dict[str, Any]] = [
    {
        "connector_id": "CONN-MES-PUSH",
        "name": "MES 车间派工单自动回推",
        "system_type": "MES Webhook",
        "direction": "push",
        "endpoint_url": "https://mes.internal.example/api/dispatch/sync",
        "target_table": "active_aps_schedule",
        "schedule_cron": "on_approve",
        "is_enabled": 1,
    },
    {
        "connector_id": "CONN-ERP-PO",
        "name": "金蝶/用友 ERP 紧急请购单回推",
        "system_type": "ERP Webhook",
        "direction": "push",
        "endpoint_url": "https://erp.internal.example/api/po/requisitions",
        "target_table": "procurement_requisitions",
        "schedule_cron": "manual",
        "is_enabled": 1,
    },
]


def ensure_connectors_seeded(conn: sqlite3.Connection) -> None:
    ts = now_iso()
    for c in DEFAULT_CONNECTORS:
        if not conn.execute("SELECT 1 FROM external_connectors WHERE connector_id = ?", (c["connector_id"],)).fetchone():
            conn.execute(
                """
                INSERT INTO external_connectors
                (connector_id, name, system_type, direction, endpoint_url, auth_header_enc, target_table, schedule_cron, is_enabled, last_sync_at, last_status, created_at)
                VALUES (?,?,?,?,?,'',?,?,?,'','就绪',?)
                """,
                (c["connector_id"], c["name"], c["system_type"], c["direction"], c["endpoint_url"], c["target_table"], c["schedule_cron"], c["is_enabled"], ts),
            )


def enqueue_outbox(
    conn: Any,
    *,
    connector_id: str,
    idempotency_key: str,
    payload: dict[str, Any],
    max_retries: int = 5,
) -> str:
    """Outbox 发件箱幂等入队：相同 idempotency_key 绝不重复创建投递记录。"""
    existing = conn.execute(
        "SELECT outbox_id FROM connector_outbox WHERE idempotency_key = ?",
        (idempotency_key,),
    ).fetchone()
    if existing:
        return str(existing["outbox_id"])
    oid = f"OBX-{uuid.uuid4().hex[:10].upper()}"
    ts = now_iso()
    conn.execute(
        """
        INSERT INTO connector_outbox
        (outbox_id, connector_id, idempotency_key, payload_json, status, retry_count, max_retries, next_retry_at, last_http_code, last_error, created_at, delivered_at)
        VALUES (?,?,?,?,'pending',0,?,?,0,'',?,'')
        """,
        (oid, connector_id, idempotency_key, json.dumps(payload, ensure_ascii=False, default=str), max_retries, ts, ts),
    )
    return oid


def _mark_outbox_result(
    conn: Any,
    *,
    outbox_id: str,
    ok_flag: bool,
    http_code: int,
    err_msg: str,
) -> None:
    if not outbox_id:
        return
    ts = now_iso()
    if ok_flag:
        conn.execute(
            "UPDATE connector_outbox SET status='delivered', last_http_code=?, last_error='', delivered_at=? WHERE outbox_id=?",
            (http_code, ts, outbox_id),
        )
        return
    row = conn.execute("SELECT retry_count, max_retries FROM connector_outbox WHERE outbox_id = ?", (outbox_id,)).fetchone()
    retries = int(row["retry_count"]) + 1 if row else 1
    max_r = int(row["max_retries"]) if row else 5
    if retries >= max_r:
        conn.execute(
            "UPDATE connector_outbox SET status='dead_letter', retry_count=?, last_http_code=?, last_error=? WHERE outbox_id=?",
            (retries, http_code, err_msg[:200], outbox_id),
        )
    else:
        backoff_sec = min(1800, 30 * (4 ** (retries - 1)))
        next_at = (datetime.now() + timedelta(seconds=backoff_sec)).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "UPDATE connector_outbox SET status='pending', retry_count=?, next_retry_at=?, last_http_code=?, last_error=? WHERE outbox_id=?",
            (retries, next_at, http_code, err_msg[:200], outbox_id),
        )


def list_outbox(conn: Any, *, limit: int = 30) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM connector_outbox ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
