"""外部 ERP / WMS / MES 双向连接器管理与同步引擎（加密认证、Webhook 回推、Dry-Run 联调与日志台账）。"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import socket
import sqlite3
import time
import urllib.request
import uuid
from urllib.parse import urlparse
from datetime import datetime, timedelta
from typing import Any

from backend.app.db import security
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import aps, sop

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

_BLOCKED_HOSTNAMES = {
    "localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback",
    "metadata", "instance-data", "metadata.google.internal",
    "metadata.opc.tencentyun.com", "metadata.tencentyun.com",
}
_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home.arpa", ".localdomain", ".svc", ".cluster.local")


_ALWAYS_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "224.0.0.0/4", "240.0.0.0/4",
        "::/128", "::1/128", "fe80::/10", "ff00::/8",
    )
)

_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "100.64.0.0/10", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


def _ip_in_allowed_cidrs(ip: ipaddress._BaseAddress, conn: sqlite3.Connection | None = None) -> bool:
    from backend.app.config import get_settings

    raw_list: list[str] = list(get_settings().connector_allowed_cidrs)
    if conn is not None:
        try:
            row = conn.execute("SELECT val FROM system_kv WHERE k = 'connector_allowed_cidrs'").fetchone()
            if row and row["val"]:
                s = str(row["val"]).strip()
                if s.startswith("["):
                    raw_list.extend(str(x).strip() for x in json.loads(s) if str(x).strip())
                else:
                    raw_list.extend(x.strip() for x in s.split(",") if x.strip())
        except Exception:
            pass
    for raw in raw_list:
        try:
            net = ipaddress.ip_network(raw, strict=False)
            if ip.version == net.version and ip in net:
                return True
        except ValueError:
            continue
    return False


def _ip_is_blocked(ip: ipaddress._BaseAddress, conn: sqlite3.Connection | None = None) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return True
    for net in _ALWAYS_BLOCKED_NETWORKS:
        if ip.version == net.version and ip in net:
            return True
    # 显式配置的 CONNECTOR_ALLOWED_CIDRS / system_kv 白名单放行内网 ERP/MES，绝不放行回环/云元数据
    if _ip_in_allowed_cidrs(ip, conn=conn):
        return False
    for net in _PRIVATE_NETWORKS:
        if ip.version == net.version and ip in net:
            return True
    return False


def validate_endpoint_url(raw_url: str) -> str:
    """外部连接器 SSRF 防火墙：仅允许 http/https 公网地址，拦截回环/私网/链路本地/云元数据/危险主机名。"""
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("连接器 Endpoint URL 不能为空")
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("安全拦截：连接器仅支持 http/https 协议")
    if parsed.username or parsed.password:
        raise ValueError("安全拦截：Endpoint URL 不允许内嵌用户名/密码凭据")
    host = (parsed.hostname or "").strip().rstrip(".").lower()
    if not host:
        raise ValueError("非法的 Endpoint URL：缺少主机名")
    try:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError as exc:
        raise ValueError("非法的 Endpoint URL：端口无效") from exc

    if host in _BLOCKED_HOSTNAMES or any(host.endswith(sfx) for sfx in _BLOCKED_HOST_SUFFIXES):
        raise ValueError(f"安全拦截：禁止连接本机/内网/云元数据主机「{host}」")

    # 拒绝十进制/十六进制/八进制等混淆 IP 写法（如 2130706433 / 0x7f000001 / 0177.0.0.1）
    if re.fullmatch(r"(?:0x[0-9a-f]+|0[0-7]*|\d+)(?:\.(?:0x[0-9a-f]+|0[0-7]*|\d+)){0,3}", host):
        try:
            ip_obj = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ValueError(f"安全拦截：禁止使用混淆数字地址「{host}」") from exc
        if _ip_is_blocked(ip_obj):
            raise ValueError(f"安全拦截：禁止向回环/私网/链路本地地址 {ip_obj} 发起连接")
    else:
        ip_obj = None
        try:
            ip_obj = ipaddress.ip_address(host)
        except ValueError:
            ip_obj = None
        if ip_obj is not None and _ip_is_blocked(ip_obj):
            raise ValueError(f"安全拦截：禁止向回环/私网/链路本地地址 {ip_obj} 发起连接")

    # 域名解析后的全部 A/AAAA 记录都必须落在公网段，防 DNS 绑定内网与云元数据
    if ip_obj is None:
        resolved: list[ipaddress._BaseAddress] = []
        try:
            for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
                try:
                    resolved.append(ipaddress.ip_address(info[4][0]))
                except ValueError:
                    continue
        except OSError:
            resolved = []
        for rip in resolved:
            if _ip_is_blocked(rip):
                raise ValueError(f"安全拦截：主机 {host} 解析到内网/回环地址 {rip}，已拒绝")
    return url


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁用自动重定向，避免公网地址 302 跳转到内网/云元数据形成 SSRF 绕过。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def pull_from_connector(
    conn: sqlite3.Connection,
    connector_id: str,
    *,
    dry_run: bool = True,
    mock_payload: dict[str, Any] | None = None,
    actor: str = "数据管理员",
) -> dict[str, Any]:
    """WP-D8 入站拉取框架：从内网白名单/公网 ERP/MES 拉取标准 canonical-v1 数据包并经闸口导入。"""
    from backend.app.services import ingestion

    row = conn.execute("SELECT * FROM external_connectors WHERE connector_id = ?", (connector_id,)).fetchone()
    if not row:
        raise ValueError(f"连接器 {connector_id} 不存在")
    url = validate_endpoint_url(str(row["endpoint_url"] or ""))
    payload: dict[str, Any]
    if mock_payload is not None:
        payload = mock_payload
    else:
        auth_header = security.decrypt_secret(str(row["auth_header_enc"] or ""))
        headers = {"Accept": "application/json"}
        if auth_header:
            if ":" in auth_header:
                k, v = auth_header.split(":", 1)
                headers[k.strip()] = v.strip()
            else:
                headers["Authorization"] = f"Bearer {auth_header}"
        opener = urllib.request.build_opener(_NoRedirectHandler())
        req = urllib.request.Request(url, headers=headers, method="GET")
        with opener.open(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

    if dry_run:
        summary = {k: len(v) for k, v in payload.items() if isinstance(v, list)}
        return {"connector_id": connector_id, "dry_run": True, "url": url, "preview_counts": summary}

    res = ingestion.ingest_canonical_enterprise_pack(conn, payload, actor=actor)
    append_audit(
        conn, actor=actor, action_type="连接器入站拉取", target_obj=connector_id,
        before_val="", after_val=json.dumps(res.get("imported") or {}, ensure_ascii=False)[:220],
        approval_status="已生效", notes="WP-D8 入站 Pull 导入",
    )
    return {"connector_id": connector_id, "dry_run": False, "url": url, "result": res}


pull_connector_inbound = pull_from_connector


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


def list_connectors(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_connectors_seeded(conn)
    conns = []
    for r in conn.execute("SELECT * FROM external_connectors ORDER BY created_at DESC, connector_id ASC").fetchall():
        d = dict(r)
        has_auth = bool(d.pop("auth_header_enc", ""))
        d["has_auth"] = has_auth
        d["auth_header_masked"] = "已加密存储（******）" if has_auth else ""
        d["is_enabled"] = bool(d["is_enabled"])
        conns.append(d)
    logs = [
        dict(r)
        for r in conn.execute("SELECT * FROM connector_sync_logs ORDER BY created_at DESC LIMIT 20").fetchall()
    ]
    return {"connectors": conns, "logs": logs}


def upsert_connector(
    conn: sqlite3.Connection,
    *,
    connector_id: str | None = None,
    name: str,
    system_type: str = "ERP Webhook",
    direction: str = "push",
    endpoint_url: str,
    auth_header: str = "",
    target_table: str = "active_aps_schedule",
    schedule_cron: str = "manual",
    is_enabled: bool = True,
    actor: str = "数据管理员",
) -> dict[str, Any]:
    ensure_connectors_seeded(conn)
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("连接器名称不能为空")
    clean_url = validate_endpoint_url(endpoint_url)
    if target_table and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", target_table.strip()):
        raise ValueError("target_table 仅允许合法表名标识符")
    ts = now_iso()
    enc_auth = security.encrypt_secret(auth_header) if auth_header.strip() else ""

    if connector_id and conn.execute("SELECT 1 FROM external_connectors WHERE connector_id = ?", (connector_id,)).fetchone():
        if enc_auth:
            conn.execute(
                """
                UPDATE external_connectors
                SET name=?, system_type=?, direction=?, endpoint_url=?, auth_header_enc=?, target_table=?, schedule_cron=?, is_enabled=?
                WHERE connector_id=?
                """,
                (clean_name, system_type, direction, clean_url, enc_auth, target_table, schedule_cron, 1 if is_enabled else 0, connector_id),
            )
        else:
            conn.execute(
                """
                UPDATE external_connectors
                SET name=?, system_type=?, direction=?, endpoint_url=?, target_table=?, schedule_cron=?, is_enabled=?
                WHERE connector_id=?
                """,
                (clean_name, system_type, direction, clean_url, target_table, schedule_cron, 1 if is_enabled else 0, connector_id),
            )
        cid = connector_id
    else:
        rows = conn.execute("SELECT connector_id FROM external_connectors").fetchall()
        nums = [int(m.group(1)) for r in rows if (m := re.search(r"CONN-CUST-(\d+)", str(r["connector_id"])))]
        cid = f"CONN-CUST-{max(nums, default=0) + 1:03d}"
        conn.execute(
            """
            INSERT INTO external_connectors
            (connector_id, name, system_type, direction, endpoint_url, auth_header_enc, target_table, schedule_cron, is_enabled, last_sync_at, last_status, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,'','就绪',?)
            """,
            (cid, clean_name, system_type, direction, clean_url, enc_auth, target_table, schedule_cron, 1 if is_enabled else 0, ts),
        )
    append_audit(
        conn, actor=actor, action_type="配置外部系统连接器", target_obj=f"{cid} ({clean_name})",
        before_val="", after_val=f"{system_type} / {direction} -> {target_table}", approval_status="已生效",
        notes="认证令牌已采用 enc:v1 静态加密存储",
    )
    row = conn.execute("SELECT * FROM external_connectors WHERE connector_id = ?", (cid,)).fetchone()
    assert row is not None
    d = dict(row)
    has_auth = bool(d.pop("auth_header_enc", ""))
    d["has_auth"] = has_auth
    d["auth_header_masked"] = "已加密存储（******）" if has_auth else ""
    d["is_enabled"] = bool(d["is_enabled"])
    return d


def sync_connector(
    conn: sqlite3.Connection,
    *,
    connector_id: str,
    dry_run: bool = True,
    actor: str = "数据管理员",
) -> dict[str, Any]:
    """执行连接器同步（默认 dry_run 仿真生成标准信封与回执；dry_run=False 真实发送 HTTP Webhook）。"""
    ensure_connectors_seeded(conn)
    row = conn.execute("SELECT * FROM external_connectors WHERE connector_id = ?", (connector_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到连接器：{connector_id}")

    t0 = time.perf_counter()
    target = str(row["target_table"])
    direction = str(row["direction"])
    records: list[dict[str, Any]] = []
    if target == "active_aps_schedule":
        ov = aps.get_aps_overview(conn)
        records = [
            {
                "mo_id": it["mo_id"], "sku_id": it["sku_id"], "line_code": it["line_code"],
                "plan_qty": it["plan_qty"], "start_date": it.get("start_date", ""),
                "end_date": it.get("end_date", ""), "status": it["status"],
            }
            for it in ov["active_plan"]["items"]
            if it["status"] == "已排产"
        ]
    elif target == "procurement_requisitions":
        proc = sop.generate_procurement_requisitions(conn)
        records = proc.get("requisitions") or []
    else:
        records = [dict(r) for r in conn.execute("SELECT sku_id, sku_name, category, main_line FROM skus LIMIT 20").fetchall()]

    envelope = {
        "connector_id": connector_id,
        "system_type": row["system_type"],
        "target_table": target,
        "exported_at": now_iso(),
        "record_count": len(records),
        "records": records[:50],
    }

    http_status = 200
    status_label = "仿真成功(Dry-Run)" if dry_run else "推送成功"
    err_msg = ""
    idem_key = hashlib.sha256(
        json.dumps({"cid": connector_id, "target": target, "records": records[:50]}, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:24]
    outbox_id = ""
    if not dry_run:
        live_url = validate_endpoint_url(str(row["endpoint_url"] or ""))
        outbox_id = enqueue_outbox(conn, connector_id=connector_id, idempotency_key=idem_key, payload=envelope)
        headers = {"Content-Type": "application/json", "Idempotency-Key": idem_key}
        auth_plain = security.decrypt_secret(str(row["auth_header_enc"] or ""))
        if auth_plain:
            headers["Authorization"] = auth_plain if auth_plain.startswith("Bearer ") else f"Bearer {auth_plain}"
        req = urllib.request.Request(
            live_url,
            data=json.dumps(envelope, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            opener = urllib.request.build_opener(_NoRedirectHandler())
            with opener.open(req, timeout=10) as resp:
                http_status = int(resp.status)
            _mark_outbox_result(conn, outbox_id=outbox_id, ok_flag=http_status < 400, http_code=http_status, err_msg="")
        except Exception as exc:
            http_status = 502
            status_label = "推送失败(已入Outbox待重试)"
            err_msg = str(exc)[:200]
            _mark_outbox_result(conn, outbox_id=outbox_id, ok_flag=False, http_code=http_status, err_msg=err_msg)

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    ts = now_iso()
    lrows = conn.execute("SELECT log_id FROM connector_sync_logs").fetchall()
    nums = [int(m.group(1)) for r in lrows if (m := re.search(r"SYNC-(\d+)", str(r["log_id"])))]
    log_id = f"SYNC-{max(nums, default=0) + 1:04d}"

    conn.execute(
        """
        INSERT INTO connector_sync_logs
        (log_id, connector_id, direction, mode, row_count, http_status, status, payload_sample, error_msg, elapsed_ms, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            log_id, connector_id, direction, "dry_run" if dry_run else "live_http",
            len(records), http_status, status_label,
            json.dumps(envelope, ensure_ascii=False)[:600], err_msg, elapsed_ms, ts,
        ),
    )
    conn.execute(
        "UPDATE external_connectors SET last_sync_at=?, last_status=? WHERE connector_id=?",
        (ts, status_label, connector_id),
    )
    append_audit(
        conn, actor=actor, action_type="外部连接器同步", target_obj=f"{connector_id} ({log_id})",
        before_val="", after_val=f"{status_label} · {len(records)}条 · HTTP {http_status}",
        approval_status="已生效" if http_status < 400 else "失败", notes=err_msg or f"目标 {target}",
    )
    return {
        "log_id": log_id,
        "connector_id": connector_id,
        "mode": "dry_run" if dry_run else "live_http",
        "record_count": len(records),
        "http_status": http_status,
        "status": status_label,
        "error_msg": err_msg,
        "elapsed_ms": elapsed_ms,
        "idempotency_key": idem_key,
        "outbox_id": outbox_id,
        "envelope_preview": envelope,
    }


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
        # 指数退避：30s -> 120s -> 480s -> 1200s
        backoff_sec = min(1800, 30 * (4 ** (retries - 1)))
        next_at = (datetime.now() + timedelta(seconds=backoff_sec)).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "UPDATE connector_outbox SET status='pending', retry_count=?, next_retry_at=?, last_http_code=?, last_error=? WHERE outbox_id=?",
            (retries, next_at, http_code, err_msg[:200], outbox_id),
        )


def list_outbox(conn: Any, *, limit: int = 30) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM connector_outbox ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def process_pending_outbox(conn: Any, *, limit: int = 10) -> dict[str, int]:
    """后台 Outbox 可靠投递补偿消费者：定期捞取到期失败单携带 Idempotency-Key 重试，超限转 dead_letter。"""
    ensure_connectors_seeded(conn)
    now_s = now_iso()
    rows = conn.execute(
        """
        SELECT o.*, c.endpoint_url, c.auth_header_enc
        FROM connector_outbox o
        JOIN external_connectors c ON c.connector_id = o.connector_id
        WHERE o.status = 'pending' AND (o.next_retry_at = '' OR o.next_retry_at <= ?)
        ORDER BY o.created_at ASC
        LIMIT ?
        """,
        (now_s, limit),
    ).fetchall()
    delivered = 0
    retried = 0
    for r in rows:
        oid = str(r["outbox_id"])
        url = str(r["endpoint_url"] or "")
        try:
            url = validate_endpoint_url(url)
        except ValueError as exc:
            _mark_outbox_result(conn, outbox_id=oid, ok_flag=False, http_code=0, err_msg=str(exc)[:180])
            retried += 1
            continue
        headers = {"Content-Type": "application/json", "Idempotency-Key": str(r["idempotency_key"])}
        auth_plain = security.decrypt_secret(str(r["auth_header_enc"] or ""))
        if auth_plain:
            headers["Authorization"] = auth_plain if auth_plain.startswith("Bearer ") else f"Bearer {auth_plain}"
        req = urllib.request.Request(
            url,
            data=str(r["payload_json"] or "{}").encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            opener = urllib.request.build_opener(_NoRedirectHandler())
            with opener.open(req, timeout=8) as resp:
                code = int(resp.status)
            _mark_outbox_result(conn, outbox_id=oid, ok_flag=code < 400, http_code=code, err_msg="")
            if code < 400:
                delivered += 1
            else:
                retried += 1
        except Exception as exc:
            _mark_outbox_result(conn, outbox_id=oid, ok_flag=False, http_code=502, err_msg=str(exc)[:200])
            retried += 1
    return {"processed": len(rows), "delivered": delivered, "retried": retried}


def get_connectors_dashboard(conn: sqlite3.Connection) -> dict[str, Any]:
    """v12.7 连接器状态、同步日志与 Outbox 队列监控面板数据。"""
    ensure_connectors_seeded(conn)
    base = list_connectors(conn)
    outbox = list_outbox(conn, limit=30)
    logs = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM connector_sync_logs ORDER BY created_at DESC LIMIT 20"
        ).fetchall()
    ]
    counts = {"pending": 0, "delivered": 0, "dead_letter": 0}
    for row in conn.execute("SELECT status, COUNT(*) AS cnt FROM connector_outbox GROUP BY status").fetchall():
        st = str(row["status"] or "")
        if st in counts:
            counts[st] = int(row["cnt"] or 0)
    return {
        "connectors": base.get("connectors") or [],
        "recent_logs": logs,
        "outbox_summary": counts,
        "outbox_items": outbox,
    }


def dispatch_outbox_sandbox(
    conn: sqlite3.Connection,
    *,
    sandbox_mode: bool = True,
    limit: int = 10,
) -> dict[str, Any]:
    """
    v12.7 Outbox 投递入口：
    - sandbox_mode=True 时在本地模拟 ERP/MES 200 ACK 投递并写同步日志，便于离线/展会演示与单测闭环
    - sandbox_mode=False 时走真实 HTTP 幂等投递与指数退避重试
    """
    ensure_connectors_seeded(conn)
    if not sandbox_mode:
        return process_pending_outbox(conn, limit=limit)

    rows = conn.execute(
        "SELECT * FROM connector_outbox WHERE status = 'pending' ORDER BY created_at ASC LIMIT ?",
        (limit,),
    ).fetchall()
    delivered = 0
    for r in rows:
        oid = str(r["outbox_id"])
        cid = str(r["connector_id"])
        _mark_outbox_result(conn, outbox_id=oid, ok_flag=True, http_code=200, err_msg="")
        conn.execute(
            "INSERT INTO connector_sync_logs (log_id, connector_id, direction, mode, row_count, http_status, status, payload_sample, error_msg, elapsed_ms, created_at) "
            "VALUES (?, ?, 'push', 'sandbox_outbox', 1, 200, 'ok', ?, '', 18, ?)",
            (f"LOG-{oid[-8:]}", cid, str(r["payload_json"] or "{}")[:240], now_iso()),
        )
        delivered += 1
    return {"processed": len(rows), "delivered": delivered, "retried": 0, "mode": "sandbox"}


def replay_outbox_item(
    conn: sqlite3.Connection,
    *,
    outbox_id: str,
    actor: str = "系统管理员",
) -> dict[str, Any]:
    """一键将 dead_letter 或失败的 Outbox 事件重新置为 pending 并重置重试计数。"""
    ensure_connectors_seeded(conn)
    row = conn.execute("SELECT * FROM connector_outbox WHERE outbox_id = ?", (outbox_id,)).fetchone()
    if not row:
        raise ValueError(f"未找到 Outbox 记录：{outbox_id}")
    conn.execute(
        "UPDATE connector_outbox SET status = 'pending', retry_count = 0, next_retry_at = '', last_error = '' WHERE outbox_id = ?",
        (outbox_id,),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="Outbox死信重放",
        target_obj=outbox_id,
        before_val=str(row["status"]),
        after_val="pending",
        approval_status="已入队",
        notes=f"连接器 {row['connector_id']} 重新排队投递",
    )
    return {"outbox_id": outbox_id, "connector_id": str(row["connector_id"]), "status": "pending"}
