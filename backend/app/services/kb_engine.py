"""知识库工业级增强引擎：长文档章节切片溯源（Chunking）、规则有效期过滤与规则冲突自动检测器。"""

from __future__ import annotations

import json
import re
import uuid
from datetime import date
from typing import Any

from backend.app.db.connection import now_iso

# 互斥语义规则对：用于自动检测知识库中互相打架的生效规则
_CONFLICT_PAIRS: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
    ("加班策略冲突", ("禁止加班", "不加班", "零加班", "严禁加班"), ("允许加班", "开启加班", "增开夜班", "周末加班")),
    ("断周补0口径冲突", ("关闭断周补0", "不补0", "按单不补0"), ("开启断周补0", "断周自动补0", "缺周补0")),
    ("跨线分流策略冲突", ("禁止跨线", "不可跨线", "专产专线"), ("开启跨线", "跨线分流", "跨线调配")),
    ("退货处理口径冲突", ("隔离不训练", "剔除退货"), ("红冲净额", "跨周红冲")),
]


def _extract_scope_tokens(text: str) -> set[str]:
    """提取规则作用域实体（如 L1~L6 产线、SKU-xxxx），用于判定两条互斥规则是否作用在同一对象上。"""
    scopes = set(re.findall(r"\bL[1-6]\b", text, re.IGNORECASE))
    scopes.update(re.findall(r"\bSKU-\d{3,4}\b", text, re.IGNORECASE))
    return {s.upper() for s in scopes} or {"GLOBAL"}


def detect_rule_conflicts(conn: Any) -> list[dict[str, Any]]:
    """自动扫描全部「生效」知识库规则，识别作用域重叠且语义互斥的冲突规则对并给出仲裁建议。"""
    rows = conn.execute(
        "SELECT * FROM knowledge_rules WHERE status = '生效' ORDER BY rule_id ASC"
    ).fetchall()
    rules = [dict(r) for r in rows]
    conflicts: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str, str]] = set()

    for label, side_a_kws, side_b_kws in _CONFLICT_PAIRS:
        group_a: list[tuple[dict[str, Any], set[str]]] = []
        group_b: list[tuple[dict[str, Any], set[str]]] = []
        for r in rules:
            hay = f"{r.get('description', '')} {r.get('condition', '')} {r.get('action', '')}"
            sc = _extract_scope_tokens(hay)
            if any(k in hay for k in side_a_kws):
                group_a.append((r, sc))
            if any(k in hay for k in side_b_kws):
                group_b.append((r, sc))

        for ra, sa in group_a:
            for rb, sb in group_b:
                if ra["rule_id"] == rb["rule_id"]:
                    continue
                overlap = (sa & sb) or ("GLOBAL" in sa) or ("GLOBAL" in sb)
                if not overlap:
                    continue
                pair_key = (label, min(ra["rule_id"], rb["rule_id"]), max(ra["rule_id"], rb["rule_id"]))
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                pa = int(ra.get("priority") or 50)
                pb = int(rb.get("priority") or 50)
                winner = ra["rule_id"] if pa >= pb else rb["rule_id"]
                conflicts.append({
                    "conflict_type": label,
                    "rule_a": {"rule_id": ra["rule_id"], "description": ra["description"], "priority": pa},
                    "rule_b": {"rule_id": rb["rule_id"], "description": rb["description"], "priority": pb},
                    "overlap_scope": sorted((sa & sb) or {"GLOBAL"}),
                    "recommended_winner": winner,
                    "advice": f"建议保留高优先级规则 {winner}，或为其中一条设置生效时间窗（effective_from/effective_to）避免打架。",
                })
    return conflicts


def chunk_and_index_document(
    conn: Any,
    *,
    doc_id: str,
    filename: str,
    raw_text: str,
    chunk_size: int = 320,
    overlap: int = 50,
) -> list[dict[str, Any]]:
    """将企业上传的长 SOP/制度文档按章节与段落切片落库（含页码/章节溯源 + 轻量语义向量）。"""
    from backend.app.services.retrieval import compute_local_embedding

    text = (raw_text or "").strip()
    if not text:
        return []

    # 按章节标题或空行分段，保留原始章节名与近似页码
    paragraphs = [p.strip() for p in re.split(r"\n{2,}|(?=\n第[一二三四五六七八九十\d]+[章节条])|(?=\n#{1,3}\s)", text) if p.strip()]
    chunks: list[dict[str, Any]] = []
    cur_section = "正文"
    buf = ""
    char_offset = 0
    idx = 0
    ts = now_iso()

    def _flush(content: str, offset: int) -> None:
        nonlocal idx
        clean = content.strip()
        if not clean:
            return
        page_no = max(1, offset // 1200 + 1)
        cid = f"CHK-{uuid.uuid4().hex[:10].upper()}"
        kws = " ".join(re.findall(r"[\u4e00-\u9fff]{2,6}|[A-Za-z0-9_-]{2,16}", clean)[:24])
        vec = compute_local_embedding(f"{cur_section} {clean}")
        conn.execute(
            """
            INSERT INTO kb_chunks
            (chunk_id, doc_id, filename, section_title, page_no, chunk_index, content, keywords, embedding_json, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (cid, doc_id, filename, cur_section[:60], page_no, idx, clean, kws, json.dumps(vec), ts),
        )
        chunks.append({
            "chunk_id": cid,
            "doc_id": doc_id,
            "filename": filename,
            "section_title": cur_section[:60],
            "page_no": page_no,
            "chunk_index": idx,
            "preview": clean[:120],
        })
        idx += 1

    # 幂等覆盖同 doc_id 旧切片
    conn.execute("DELETE FROM kb_chunks WHERE doc_id = ?", (doc_id,))

    for p in paragraphs:
        first_line = p.splitlines()[0].strip()
        if re.match(r"^(#{1,3}\s|第[一二三四五六七八九十\d]+[章节条]|\d+\.\d+\s)", first_line) and len(first_line) <= 45:
            if buf:
                _flush(buf, char_offset)
                buf = ""
            cur_section = first_line.lstrip("# ").strip()
        if len(buf) + len(p) + 1 <= chunk_size:
            buf = f"{buf}\n{p}".strip()
        else:
            if buf:
                _flush(buf, char_offset)
                tail = buf[-overlap:] if overlap > 0 and len(buf) > overlap else ""
                buf = f"{tail}\n{p}".strip()
            else:
                for pos in range(0, len(p), max(80, chunk_size - overlap)):
                    _flush(p[pos : pos + chunk_size], char_offset + pos)
                buf = ""
        char_offset += len(p) + 2

    if buf:
        _flush(buf, char_offset)
    return chunks
