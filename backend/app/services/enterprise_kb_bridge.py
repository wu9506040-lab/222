"""企业级大知识库双协议桥接器（HTTP REST API / MCP JSON-RPC 2.0 / 本地仿真沙箱）+ AI 四道防线自动蒸馏引擎。

核心设计：
- 上游同事企业知识库（大湖）支持 HTTP API 或 MCP Server 一键切换，零代码改动；
- 防线 1（AI 安检门）：自动剔除 HR/行政/财务/草稿/作废噪音（砍掉 95% 杂音）；
- 防线 2（冷热分流）：热规则自动增量蒸馏编译进本地计划规则库，冷知识按需联邦检索兜底；
- 防线 3（权威度 + 时间衰减重排 + 冲突仲裁）：L1 红头文件 > L2 协议 > L3 纪要 > L4 群聊，旧文档自动降权，冲突推追问；
- 防线 4（RBAC 权限透传）：联邦检索强制透传当前用户角色，杜绝越权召回。
"""

from __future__ import annotations

import json
import math
import urllib.parse
import urllib.request
from datetime import date, datetime
from typing import Any

from backend.app.db import security
from backend.app.db.connection import append_audit, now_iso
from backend.app.services import autonomy_and_docs, kb_engine, tracing

DEFAULT_ALLOWED_DOMAINS = ["供应链", "生产工艺", "计划PMC", "质量SOP", "采购", "销售促销"]

# 权威等级权重：正式红头文件 > 客户正式协议 > 会议纪要 > 群聊闲扯
AUTHORITY_WEIGHTS: dict[str, float] = {
    "L1": 1.35,
    "L2": 1.15,
    "L3": 0.85,
    "L4": 0.55,
}
AUTHORITY_RANK: dict[str, int] = {"L1": 1, "L2": 2, "L3": 3, "L4": 4}

# 明确屏蔽的非供应链杂音域与关键词
_NOISE_DOMAINS = ("人事", "HR", "行政", "财务", "报销", "党建", "后勤", "考勤", "食堂", "法务通用")
_NOISE_TITLE_KWS = ("餐补", "调休", "报销", "公积金", "年假", "食堂", "空调", "停车", "团建", "班车")

# 供应链强相关语义锚点（用于同事大库未打标签时的 AI 安检分类器）
_SC_DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "aps": ("排产", "排程", "产线", "换线", "转产", "CIP", "清洗", "过敏原", "交叉污染", "加班", "夜班", "冻结", "工单", "节拍"),
    "demand": ("预测", "大促", "促销", "断货", "缺货", "退货", "红冲", "冷启动", "新品", "销量", "弹性", "渠道"),
    "sop": ("产能", "产销", "外协", "代工", "库存", "齐套", "BOM", "物料", "采购", "交期", "违约", "安全库存", "保质期"),
    "quality": ("质量", "SOP", "工艺", "检验", "杀菌", "效期", "临期", "批次"),
}

# 内置企业大库联调沙箱文档（故意混入 HR/行政噪音与过期旧版，用于实测四道防线）
MOCK_ENTERPRISE_KB_DOCS: list[dict[str, Any]] = [
    {
        "doc_id": "EKB-DOC-HR-01",
        "title": "2026年员工加班调休与晚餐补贴报销制度",
        "domain": "人事HR",
        "status": "published",
        "authority_level": "L1",
        "updated_at": "2026-11-20",
        "source_channel": "钉钉OA",
        "source_url": "https://kb.internal.example/docs/EKB-DOC-HR-01",
        "content": "员工工作日加班满2小时可申请30元加班餐补并按1:1计入调休，每月5日前在OA报销。",
    },
    {
        "doc_id": "EKB-DOC-ADM-02",
        "title": "办公区空调温度与茶水间管理办法",
        "domain": "行政后勤",
        "status": "published",
        "authority_level": "L2",
        "updated_at": "2026-10-01",
        "source_channel": "企微文档",
        "source_url": "https://kb.internal.example/docs/EKB-DOC-ADM-02",
        "content": "夏季办公区空调温度不得低于26度，下班前最后离开人员需关闭电源。",
    },
    {
        "doc_id": "EKB-DOC-SOP-OLD",
        "title": "2023版包装线换线作业指导书（已作废）",
        "domain": "生产工艺",
        "status": "archived",
        "authority_level": "L1",
        "updated_at": "2023-05-12",
        "source_channel": "SharePoint",
        "source_url": "https://kb.internal.example/docs/EKB-DOC-SOP-OLD",
        "content": "2023年旧版规定：坚果转产常规糖果仅需清洗15分钟，L4线允许每日加班4小时。",
    },
    {
        "doc_id": "EKB-DOC-SOP-2026",
        "title": "2026正式版：华东厂过敏原转产与L4礼盒线工艺规范 v3",
        "domain": "生产工艺",
        "status": "published",
        "authority_level": "L1",
        "updated_at": "2026-12-01",
        "source_channel": "MES文档库",
        "source_url": "https://kb.internal.example/docs/EKB-DOC-SOP-2026",
        "content": (
            "第一章 过敏原与交叉污染控制\n"
            "凡含坚果、花生原料转产至常规产品，必须执行55分钟CIP深度清洗并做过敏原试纸复核。\n\n"
            "第二章 瓶颈礼盒线排产红线\n"
            "L4礼盒线每日最大加班上限2小时，优先保障山姆与天猫大促核心SKU交付，支持跨线自动分流。"
        ),
    },
    {
        "doc_id": "EKB-DOC-CUST-SAM",
        "title": "山姆会员店2026-2027年度供货与延迟交付违约补充协议",
        "domain": "销售促销",
        "status": "published",
        "authority_level": "L2",
        "updated_at": "2026-11-28",
        "source_channel": "法务合同库",
        "source_url": "https://kb.internal.example/docs/EKB-DOC-CUST-SAM",
        "content": (
            "山姆渠道春节档期（12月-1月）礼盒类商品交付准时率不得低于95%，"
            "延迟交货超过48小时按该批次货值3%计收违约金；大促加急补单需在24小时内确认齐套与交期。"
        ),
    },
    {
        "doc_id": "EKB-DOC-CHAT-09",
        "title": "11月产销群聊随手记（未审批草稿）",
        "domain": "计划PMC",
        "status": "draft",
        "authority_level": "L4",
        "updated_at": "2026-11-15",
        "source_channel": "企微群聊",
        "source_url": "https://kb.internal.example/docs/EKB-DOC-CHAT-09",
        "content": "某销售在群里随口说下个月可能要翻倍备货，但尚未走正式审核流程。",
    },
]


def ensure_external_kb_seeded(conn: Any) -> None:
    if not conn.execute("SELECT 1 FROM external_kb_sources WHERE source_id = 'EKB-DEFAULT'").fetchone():
        conn.execute(
            """
            INSERT INTO external_kb_sources
            (source_id, name, protocol, endpoint_url, auth_header_enc, mcp_search_tool, mcp_changes_tool,
             allowed_domains_json, min_authority, fallback_rrf_threshold, auto_distill_enabled, is_enabled,
             last_cursor, last_sync_at, last_status, updated_at)
            VALUES ('EKB-DEFAULT', '企业级总知识库桥接（预留：HTTP API / MCP 双协议）', 'mock_sandbox',
                    'https://enterprise-kb.internal.example/api/v1', '', 'kb_search', 'kb_list_changes',
                    ?, 'L2', 0.025, 1, 1, '', '', '就绪(仿真预留)', ?)
            """,
            (json.dumps(DEFAULT_ALLOWED_DOMAINS, ensure_ascii=False), now_iso()),
        )


def _hydrate_source(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["has_auth"] = bool(d.pop("auth_header_enc", ""))
    d["auto_distill_enabled"] = bool(d["auto_distill_enabled"])
    d["is_enabled"] = bool(d["is_enabled"])
    try:
        d["allowed_domains"] = json.loads(d.pop("allowed_domains_json", "[]") or "[]")
    except Exception:
        d["allowed_domains"] = list(DEFAULT_ALLOWED_DOMAINS)
    return d


def list_external_kb_sources(conn: Any) -> dict[str, Any]:
    ensure_external_kb_seeded(conn)
    rows = conn.execute("SELECT * FROM external_kb_sources ORDER BY source_id ASC").fetchall()
    return {
        "sources": [_hydrate_source(r) for r in rows],
        "protocols": [
            {"id": "mock_sandbox", "label": "本地联调仿真沙箱（同事库未上线前验证四道防线）"},
            {"id": "http_api", "label": "标准 HTTP REST API（POST /search + GET /changes）"},
            {"id": "mcp_http", "label": "MCP Server（JSON-RPC 2.0 tools/call 标准协议）"},
        ],
        "contract_summary": {
            "http_endpoints": ["POST {endpoint_url}/search", "GET {endpoint_url}/changes?since={cursor}&domains=..."],
            "mcp_tools": ["kb_search(query, top_k, filters, user_role)", "kb_list_changes(since, domains, limit)"],
            "required_doc_fields": ["doc_id", "title", "domain", "status", "authority_level", "updated_at", "content", "source_url"],
        },
    }


def update_external_kb_source(
    conn: Any,
    *,
    source_id: str,
    name: str | None = None,
    protocol: str | None = None,
    endpoint_url: str | None = None,
    auth_header: str | None = None,
    mcp_search_tool: str | None = None,
    mcp_changes_tool: str | None = None,
    allowed_domains: list[str] | None = None,
    min_authority: str | None = None,
    fallback_rrf_threshold: float | None = None,
    auto_distill_enabled: bool | None = None,
    is_enabled: bool | None = None,
    actor: str = "数据管理员",
) -> dict[str, Any]:
    ensure_external_kb_seeded(conn)
    row = conn.execute("SELECT * FROM external_kb_sources WHERE source_id = ?", (source_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到外部知识库配置：{source_id}")
    cur = dict(row)
    proto = protocol if protocol in ("mock_sandbox", "http_api", "mcp_http") else cur["protocol"]
    enc_auth = security.encrypt_secret(auth_header) if (auth_header and auth_header.strip()) else cur["auth_header_enc"]
    dom_json = json.dumps(allowed_domains, ensure_ascii=False) if allowed_domains is not None else cur["allowed_domains_json"]
    min_auth = min_authority if min_authority in AUTHORITY_RANK else cur["min_authority"]
    ts = now_iso()

    conn.execute(
        """
        UPDATE external_kb_sources
        SET name=?, protocol=?, endpoint_url=?, auth_header_enc=?, mcp_search_tool=?, mcp_changes_tool=?,
            allowed_domains_json=?, min_authority=?, fallback_rrf_threshold=?, auto_distill_enabled=?, is_enabled=?, updated_at=?
        WHERE source_id=?
        """,
        (
            (name or cur["name"]).strip(),
            proto,
            (endpoint_url if endpoint_url is not None else cur["endpoint_url"]).strip(),
            enc_auth,
            (mcp_search_tool or cur["mcp_search_tool"]).strip(),
            (mcp_changes_tool or cur["mcp_changes_tool"]).strip(),
            dom_json,
            min_auth,
            float(fallback_rrf_threshold) if fallback_rrf_threshold is not None else float(cur["fallback_rrf_threshold"]),
            int(cur["auto_distill_enabled"] if auto_distill_enabled is None else bool(auto_distill_enabled)),
            int(cur["is_enabled"] if is_enabled is None else bool(is_enabled)),
            ts,
            source_id,
        ),
    )
    append_audit(
        conn, actor=actor, action_type="更新企业知识库桥接配置", target_obj=source_id,
        before_val=cur["protocol"], after_val=f"protocol={proto}, min_auth={min_auth}",
        approval_status="已生效", notes="支持 HTTP REST / MCP 双协议无缝切换",
    )
    upd = conn.execute("SELECT * FROM external_kb_sources WHERE source_id = ?", (source_id,)).fetchone()
    return _hydrate_source(upd)


# ============================================================================
# 防线 1：AI 安检门分类器（过滤 HR/行政/财务/作废/草稿，自动打供应链标签）
# ============================================================================


def classify_doc_relevance(
    doc: dict[str, Any],
    *,
    allowed_domains: list[str],
    min_authority: str = "L2",
) -> dict[str, Any]:
    """判定外部企业大知识库文档是否应放行进入计划域知识集市。"""
    title = str(doc.get("title") or "")
    domain = str(doc.get("domain") or "")
    status = str(doc.get("status") or "published").strip().lower()
    authority = str(doc.get("authority_level") or "L3").strip().upper()
    content = str(doc.get("content") or "")

    # 1. 删除/归档作废事件单独识别（用于清理本地“幽灵旧规则”）
    if status in ("deleted", "archived", "obsolete", "作废", "已作废"):
        return {"pass": False, "action": "invalidate", "reason": f"文档状态为 {status}，触发本地旧切片失效", "mapped_domain": "archived"}

    # 2. 草稿直接拦截
    if status in ("draft", "草稿", "pending"):
        return {"pass": False, "action": "drop_noise", "reason": "未正式发布草稿，禁止污染计划规则", "mapped_domain": "noise"}

    # 3. 权威度门禁（如设置 L2，则拦掉 L3 会议纪要与 L4 群聊）
    if AUTHORITY_RANK.get(authority, 4) > AUTHORITY_RANK.get(min_authority, 2):
        return {"pass": False, "action": "drop_noise", "reason": f"权威度 {authority} 低于门禁 {min_authority}（屏蔽闲聊/低权文档）", "mapped_domain": "noise"}

    # 4. 明确非供应链噪音域/标题词一票否决
    if any(n in domain for n in _NOISE_DOMAINS) or any(k in title for k in _NOISE_TITLE_KWS):
        return {"pass": False, "action": "drop_noise", "reason": f"命中非供应链噪音域（{domain or title[:18]}），已拦截", "mapped_domain": "noise"}

    # 5. 供应链域匹配（有明确标签直接放行；无标签时走关键词语义分类）
    hay = f"{title} {domain} {content}"
    domain_hit = any(ad in domain for ad in allowed_domains) if domain else False
    scores = {k: sum(1 for kw in kws if kw in hay) for k, kws in _SC_DOMAIN_KEYWORDS.items()}
    best_dom, best_cnt = max(scores.items(), key=lambda x: x[1])

    if domain_hit or best_cnt >= 2:
        return {
            "pass": True,
            "action": "admit",
            "reason": f"通过安检（域={domain or best_dom}，权威={authority}，命中供应链信号 {best_cnt} 项）",
            "mapped_domain": best_dom if best_cnt > 0 else "sop",
            "authority_level": authority,
        }
    return {"pass": False, "action": "drop_noise", "reason": "与预测/排产/产销/物料无显著业务关联，已拦截", "mapped_domain": "noise"}


# ============================================================================
# 双协议底层通信：HTTP REST API & MCP Streamable HTTP (JSON-RPC 2.0)
# ============================================================================


def _build_auth_headers(enc_auth: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    plain = security.decrypt_secret(enc_auth or "")
    if plain:
        headers["Authorization"] = plain if plain.startswith("Bearer ") else f"Bearer {plain}"
    return headers


def _call_mcp_tool(endpoint_url: str, headers: dict[str, str], tool_name: str, arguments: dict[str, Any]) -> Any:
    """标准 MCP JSON-RPC 2.0 tools/call 客户端。"""
    rpc_body = {
        "jsonrpc": "2.0",
        "id": f"mcp-{int(datetime.now().timestamp() * 1000)}",
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }
    req = urllib.request.Request(
        endpoint_url,
        data=json.dumps(rpc_body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    if "error" in raw:
        raise RuntimeError(f"MCP 工具 {tool_name} 返回错误：{raw['error']}")
    result = raw.get("result") or {}
    # 兼容 MCP structuredContent 或 content[0].text JSON
    if isinstance(result.get("structuredContent"), (dict, list)):
        return result["structuredContent"]
    contents = result.get("content") or []
    if contents and isinstance(contents[0], dict) and contents[0].get("text"):
        try:
            return json.loads(contents[0]["text"])
        except Exception:
            return {"items": [{"content": contents[0]["text"]}]}
    return result


def _fetch_changes_from_source(source_row: dict[str, Any], *, since: str) -> tuple[list[dict[str, Any]], str]:
    proto = str(source_row["protocol"])
    allowed = json.loads(source_row["allowed_domains_json"] or "[]")
    if proto == "mock_sandbox":
        return list(MOCK_ENTERPRISE_KB_DOCS), now_iso()

    headers = _build_auth_headers(str(source_row.get("auth_header_enc") or ""))
    url = str(source_row.get("endpoint_url") or "").rstrip("/")
    if not url:
        raise ValueError("外部知识库 endpoint_url 未配置")

    if proto == "mcp_http":
        data = _call_mcp_tool(
            url,
            headers,
            str(source_row.get("mcp_changes_tool") or "kb_list_changes"),
            {"since": since, "domains": allowed, "limit": 50},
        )
        items = data.get("items") or data.get("docs") or (data if isinstance(data, list) else [])
        cursor = str(data.get("next_cursor") or now_iso()) if isinstance(data, dict) else now_iso()
        return items, cursor

    # http_api
    qs = urllib.parse.urlencode({"since": since, "domains": ",".join(allowed)})
    req = urllib.request.Request(f"{url}/changes?{qs}", headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = data.get("items") or data.get("docs") or (data if isinstance(data, list) else [])
    cursor = str(data.get("next_cursor") or now_iso()) if isinstance(data, dict) else now_iso()
    return items, cursor


def _query_raw_from_source(
    source_row: dict[str, Any],
    *,
    query: str,
    top_k: int,
    user_role: str,
) -> list[dict[str, Any]]:
    proto = str(source_row["protocol"])
    allowed = json.loads(source_row["allowed_domains_json"] or "[]")
    if proto == "mock_sandbox":
        return list(MOCK_ENTERPRISE_KB_DOCS)

    headers = _build_auth_headers(str(source_row.get("auth_header_enc") or ""))
    url = str(source_row.get("endpoint_url") or "").rstrip("/")
    if not url:
        return []

    filters = {"domains": allowed, "status": "published", "user_role": user_role or "计划员"}
    if proto == "mcp_http":
        data = _call_mcp_tool(
            url,
            headers,
            str(source_row.get("mcp_search_tool") or "kb_search"),
            {"query": query, "top_k": top_k, "filters": filters, "user_role": user_role or "计划员"},
        )
        return data.get("chunks") or data.get("items") or (data if isinstance(data, list) else [])

    # http_api
    body = {"query": query, "top_k": top_k, "filters": filters, "user_role": user_role or "计划员"}
    req = urllib.request.Request(
        f"{url}/search",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data.get("chunks") or data.get("items") or (data if isinstance(data, list) else [])


# ============================================================================
# 防线 2：AI 自动化增量同步与热规则蒸馏管道
# ============================================================================


def sync_and_distill_external_kb(
    conn: Any,
    *,
    source_id: str = "EKB-DEFAULT",
    actor: str = "AI自动蒸馏引擎",
) -> dict[str, Any]:
    """AI 自动化消费同事企业大知识库：安检去噪 -> 失效作废清理 -> 切片入库 -> 规则编译草案 -> 冲突检测。"""
    ensure_external_kb_seeded(conn)
    row = conn.execute("SELECT * FROM external_kb_sources WHERE source_id = ?", (source_id,)).fetchone()
    if row is None:
        raise ValueError(f"未找到外部知识库配置：{source_id}")
    src = dict(row)
    allowed = json.loads(src["allowed_domains_json"] or "[]")
    min_auth = str(src["min_authority"] or "L2")
    auto_distill = bool(src["auto_distill_enabled"])

    with tracing.start_span(conn, span_kind="tool", name=f"external_kb_distill:{src['protocol']}"):
        docs, next_cursor = _fetch_changes_from_source(src, since=str(src.get("last_cursor") or ""))
        admitted: list[dict[str, Any]] = []
        dropped_noise: list[dict[str, Any]] = []
        invalidated_docs: list[str] = []
        total_chunks = 0
        distilled_imports: list[str] = []

        for d in docs:
            verdict = classify_doc_relevance(d, allowed_domains=allowed, min_authority=min_auth)
            doc_id = str(d.get("doc_id") or "")
            title = str(d.get("title") or doc_id)
            if verdict["action"] == "invalidate":
                conn.execute("DELETE FROM kb_chunks WHERE doc_id = ?", (doc_id,))
                invalidated_docs.append(f"{doc_id} ({title})")
                continue
            if not verdict["pass"]:
                dropped_noise.append({"doc_id": doc_id, "title": title, "reason": verdict["reason"]})
                continue

            # 通过安检：切片入库供本地混合检索（毫秒级、零外部延迟）
            chunks = kb_engine.chunk_and_index_document(
                conn,
                doc_id=doc_id,
                filename=title,
                raw_text=str(d.get("content") or ""),
            )
            total_chunks += len(chunks)

            # 若开启 AI 自动规则蒸馏，编译结构化规则草案（不直接盲目覆盖现行规则）
            imp_id = ""
            if auto_distill:
                imp = autonomy_and_docs.parse_rule_document(
                    conn,
                    filename=title,
                    raw_text=str(d.get("content") or ""),
                    auto_apply=False,
                    actor=actor,
                )
                imp_id = str(imp.get("import_id") or "")
                if imp_id:
                    distilled_imports.append(imp_id)

            admitted.append({
                "doc_id": doc_id,
                "title": title,
                "domain": verdict["mapped_domain"],
                "authority": verdict.get("authority_level", "L2"),
                "chunks_indexed": len(chunks),
                "distilled_import_id": imp_id,
                "source_url": str(d.get("source_url") or ""),
            })

        conflicts = kb_engine.detect_rule_conflicts(conn)
        ts = now_iso()
        status_txt = f"已同步({src['protocol']}): 放行{len(admitted)}/拦噪{len(dropped_noise)}/作废{len(invalidated_docs)}"
        conn.execute(
            "UPDATE external_kb_sources SET last_cursor=?, last_sync_at=?, last_status=?, updated_at=? WHERE source_id=?",
            (next_cursor, ts, status_txt, ts, source_id),
        )
        append_audit(
            conn, actor=actor, action_type="企业知识库AI安检蒸馏", target_obj=source_id,
            before_val=f"扫描 {len(docs)} 篇", after_val=status_txt,
            approval_status="已生效", notes=f"新增切片 {total_chunks} 条，规则草案 {len(distilled_imports)} 份",
        )

    return {
        "source_id": source_id,
        "protocol": src["protocol"],
        "scanned_count": len(docs),
        "admitted_count": len(admitted),
        "dropped_noise_count": len(dropped_noise),
        "invalidated_count": len(invalidated_docs),
        "chunks_indexed": total_chunks,
        "distilled_imports": distilled_imports,
        "admitted_docs": admitted,
        "dropped_noise": dropped_noise,
        "invalidated_docs": invalidated_docs,
        "active_rule_conflicts": len(conflicts),
        "status": status_txt,
    }


# ============================================================================
# 防线 3：冷知识联邦二级兜底检索 + 权威度/时间衰减重排
# ============================================================================


def _time_decay_factor(updated_at_str: str) -> float:
    """时间衰减因子：最近 1 年权重 ~1.0，越旧指数衰减，避免 2023 年老文档淹没新规则。"""
    if not updated_at_str:
        return 0.85
    try:
        dt = date.fromisoformat(updated_at_str[:10])
        age_days = max(0, (date.today() - dt).days)
        return round(max(0.45, math.exp(-age_days / 730.0)), 3)
    except ValueError:
        return 0.85


def federated_search_external_kb(
    conn: Any,
    *,
    query: str,
    top_k: int = 4,
    user_role: str = "计划员",
    source_id: str = "EKB-DEFAULT",
) -> dict[str, Any]:
    """按需联邦检索企业大知识库：强制过安检去噪 + 权威度×时间衰减重排，透传用户角色防越权。"""
    from backend.app.core.embeddings import _cosine, compute_local_embedding

    ensure_external_kb_seeded(conn)
    row = conn.execute("SELECT * FROM external_kb_sources WHERE source_id = ? AND is_enabled = 1", (source_id,)).fetchone()
    if row is None:
        return {"enabled": False, "hits": [], "filtered_noise_count": 0}
    src = dict(row)
    allowed = json.loads(src["allowed_domains_json"] or "[]")
    min_auth = str(src["min_authority"] or "L2")

    try:
        raw_items = _query_raw_from_source(src, query=query, top_k=max(10, top_k * 3), user_role=user_role)
    except Exception as exc:
        return {"enabled": True, "protocol": src["protocol"], "error": str(exc)[:180], "hits": [], "filtered_noise_count": 0}

    q_vec = compute_local_embedding(query)
    reranked: list[dict[str, Any]] = []
    filtered_noise = 0

    for item in raw_items:
        verdict = classify_doc_relevance(item, allowed_domains=allowed, min_authority=min_auth)
        if not verdict["pass"]:
            filtered_noise += 1
            continue
        content = str(item.get("content") or "")
        title = str(item.get("title") or item.get("doc_id") or "")
        base_score = float(item.get("score") or 0.0)
        if base_score <= 0:
            base_score = max(0.0, _cosine(q_vec, compute_local_embedding(f"{title} {content}")))
        if base_score < 0.12 and query.strip() not in f"{title} {content}":
            continue
        auth = str(item.get("authority_level") or "L2").upper()
        auth_w = AUTHORITY_WEIGHTS.get(auth, 0.8)
        decay_w = _time_decay_factor(str(item.get("updated_at") or ""))
        final_score = round(base_score * auth_w * decay_w, 4)

        reranked.append({
            "source_type": "enterprise_kb",
            "id": str(item.get("doc_id") or ""),
            "title": title,
            "citation": f"企业知识库《{title}》({auth} · {item.get('source_channel', src['protocol'])})",
            "snippet": content[:240],
            "rrf_score": final_score,
            "bm25_score": round(base_score, 3),
            "semantic_score": round(base_score, 3),
            "meta": {
                "authority_level": auth,
                "authority_weight": auth_w,
                "time_decay": decay_w,
                "updated_at": str(item.get("updated_at") or ""),
                "source_url": str(item.get("source_url") or ""),
                "protocol": src["protocol"],
            },
        })

    reranked.sort(key=lambda x: x["rrf_score"], reverse=True)
    return {
        "enabled": True,
        "protocol": src["protocol"],
        "user_role_forwarded": user_role,
        "filtered_noise_count": filtered_noise,
        "hits": reranked[:top_k],
    }


from backend.app.core import hooks as _hooks

_hooks.register_hook("kb.federated_search", federated_search_external_kb)
