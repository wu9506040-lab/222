"""统一多模态文档与图片解析器：支持 PDF / Word / Excel / 文本与订单截图（Vision LLM + 本地降级）。"""

from __future__ import annotations

import base64
import io
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, timedelta
from typing import Any

import openpyxl

from backend.app.core import llm_client

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def extract_text_from_file(
    filename: str,
    content: bytes,
    *,
    conn: sqlite3.Connection | None = None,
    hint_text: str = "",
) -> dict[str, Any]:
    """从 .pdf / .docx / .xlsx / .md / .txt / .csv / 图片中提取纯文本，返回 {text, mode, pages}。"""
    lower = (filename or "").lower()

    # 1. PDF（pypdf 文本抽取 + 扫描件 Vision LLM 兜底）
    if lower.endswith(".pdf"):
        pages_text: list[str] = []
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(io.BytesIO(content))
            for pg in reader.pages:
                t = (pg.extract_text() or "").strip()
                if t:
                    pages_text.append(t)
            joined = "\n".join(pages_text).strip()
            if joined:
                return {"text": joined, "mode": "pdf_text", "pages": len(reader.pages)}
        except ImportError:
            # 兜底：尝试从简单 PDF 字节流中提取可见文本
            pass
        except Exception as exc:
            if not hint_text:
                raise ValueError(f"解析 PDF 失败：{exc}") from exc

        # 扫描件 PDF 或无文本层：回退到用户附带说明或提示
        if hint_text.strip():
            return {"text": hint_text.strip(), "mode": "pdf_hint_fallback", "pages": 1}
        raw_ascii = re.findall(rb"[A-Za-z0-9_\-./:]{4,}", content)
        fallback = " ".join(x.decode("ascii", errors="ignore") for x in raw_ascii[:80])
        return {
            "text": fallback or f"（已上传扫描件 PDF《{filename}》，未检测到可复制文本层，请配置视觉大模型或补充文字说明）",
            "mode": "pdf_scanned_fallback",
            "pages": 1,
        }

    # 2. 图片/截图（支持 Vision LLM；无 Key 时优雅降级为 hint_text 或文件名提取）
    if lower.endswith(IMAGE_EXTS):
        if conn is not None and llm_client.get_effective_llm_config(conn).configured:
            b64 = base64.b64encode(content).decode("ascii")
            mime = "image/png" if lower.endswith(".png") else "image/jpeg"
            extracted = _call_vision_llm_extract(conn, b64=b64, mime=mime, hint_text=hint_text)
            if extracted:
                return {"text": extracted, "mode": "vision_llm", "pages": 1}
        if hint_text.strip():
            return {"text": hint_text.strip(), "mode": "image_hint_fallback", "pages": 1}
        return {
            "text": f"图片《{filename}》已接收（当前未配置视觉大模型 Key，可补充文字说明或配置支持多模态的 LLM 自动 OCR）",
            "mode": "image_offline_notice",
            "pages": 1,
        }

    # 3. Word (.docx)
    if lower.endswith(".docx"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            texts = [el.text for el in root.iter() if el.tag.endswith("}t") and el.text]
            return {"text": "\n".join(texts), "mode": "docx_xml", "pages": 1}
        except Exception as exc:
            raise ValueError(f"解析 .docx 文档失败：{exc}") from exc

    # 4. Excel (.xlsx / .xlsm)
    if lower.endswith((".xlsx", ".xlsm")):
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
        lines: list[str] = []
        for sname in wb.sheetnames:
            ws = wb[sname]
            for row in ws.iter_rows(values_only=True):
                vals = [str(c).strip() for c in row if c is not None and str(c).strip()]
                if vals:
                    lines.append(" | ".join(vals))
        return {"text": "\n".join(lines), "mode": "excel_rows", "pages": len(wb.sheetnames)}

    # 5. 纯文本 / Markdown / CSV
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return {"text": content.decode(enc), "mode": "plain_text", "pages": 1}
        except UnicodeDecodeError:
            continue
    raise ValueError("无法解码该文件，请使用 PDF / Word(.docx) / Excel / 图片 / UTF-8 文本")


def _call_vision_llm_extract(
    conn: sqlite3.Connection,
    *,
    b64: str,
    mime: str,
    hint_text: str = "",
) -> str:
    """使用 OpenAI 兼容多模态接口提取图片中的文字与订单/制度信息，失败时安静返回空串交由降级路径。"""
    import urllib.request

    cfg = llm_client.get_effective_llm_config(conn)
    if not cfg.configured:
        return ""
    url = cfg.base_url.rstrip("/") + "/chat/completions"
    prompt = "请准确提取图片中的全部业务文字（重点包含商品编码/名称、数量、交期、客户、产线或规则条款），直接输出纯文本。"
    if hint_text.strip():
        prompt += f"\n补充上下文：{hint_text.strip()}"
    payload = {
        "model": cfg.model,
        "temperature": 0.1,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            }
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg.api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    except Exception:
        return ""


def parse_urgent_order_payload(
    conn: sqlite3.Connection,
    *,
    raw_text: str,
    filename: str = "",
    extract_mode: str = "plain_text",
) -> dict[str, Any]:
    """从任意订单文本 / PDF / 截图提取结果中识别 {customer, sku_id, sku_name, qty, due_date, confidence}。"""
    skus = [dict(r) for r in conn.execute("SELECT sku_id, sku_name, category, main_line FROM skus ORDER BY sku_id").fetchall()]
    text = (raw_text or "").strip()

    # 1. 匹配 SKU（先精确 SKU-xxxx，再按品名关键词模糊匹配）
    matched_sku: dict[str, Any] | None = None
    m_sku = re.search(r"SKU[-_]?(\d{3,4})", text, re.I)
    if m_sku:
        target_id = f"SKU-{m_sku.group(1)}"
        matched_sku = next((s for s in skus if s["sku_id"].upper() == target_id.upper()), None)
    if matched_sku is None and text:
        best_score = 0
        for s in skus:
            name = str(s["sku_name"])
            score = sum(1 for tok in re.findall(r"[\u4e00-\u9fa5]{2,}", name) if tok in text)
            if name in text:
                score += 10
            if s["category"] and str(s["category"]) in text:
                score += 1
            if score > best_score:
                best_score = score
                matched_sku = s
    if matched_sku is None and skus:
        matched_sku = next((s for s in skus if s["sku_id"] == "SKU-1002"), skus[0])

    # 2. 提取数量（全站成品计量单位统一为「箱」，严禁误乘 12）
    qty = 800.0
    m_qty = re.search(r"(\d+(?:\.\d+)?)\s*(?:箱|件|盒|瓶|包|罐|套)", text)
    if not m_qty:
        m_qty = re.search(r"(?:数量|加急|急单|采购|订购|要货|加单|订单)[:：\s]*(\d+(?:\.\d+)?)", text)
    if m_qty:
        qty = float(m_qty.group(1))

    # 3. 提取交期（支持 2026-12-11 / 12月12日 / 明天 / 后天 / 3天后）
    ent = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    try:
        base_d = date.fromisoformat(str(ent["as_of_date"])[:10]) if (ent and ent["as_of_date"]) else date(2026, 12, 7)
    except ValueError:
        base_d = date(2026, 12, 7)
    due_date = (base_d + timedelta(days=4)).isoformat()

    m_iso = re.search(r"(202\d[-/.]\d{1,2}[-/.]\d{1,2})", text)
    m_cn = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", text)
    m_days = re.search(r"(\d+)\s*天(?:内|后)", text)
    if m_iso:
        parts = re.split(r"[-/.]", m_iso.group(1))
        due_date = f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    elif m_cn:
        mo, dy = int(m_cn.group(1)), int(m_cn.group(2))
        yr = base_d.year + (1 if mo < base_d.month else 0)
        due_date = f"{yr:04d}-{mo:02d}-{dy:02d}"
    elif m_days:
        due_date = (base_d + timedelta(days=max(1, int(m_days.group(1))))).isoformat()
    elif "后天" in text:
        due_date = (base_d + timedelta(days=2)).isoformat()
    elif "明天" in text:
        due_date = (base_d + timedelta(days=1)).isoformat()

    # 4. 提取客户名
    customer = "重点渠道客户"
    m_cust = re.search(r"(?:客户|渠道|买方|采购方)[:：\s]*([^\s，。,；;\n]{2,16})", text)
    if m_cust:
        customer = m_cust.group(1).strip()
    else:
        for cand in ("山姆", "盒马", "天猫", "京东", "沃尔玛", "永辉", "大润发", "抖音"):
            if cand in text:
                customer = f"{cand}渠道"
                break

    conf = 0.92 if (m_sku and m_qty and (m_iso or m_cn)) else (0.80 if (m_qty or m_sku) else 0.65)
    return {
        "customer": customer,
        "sku_id": matched_sku["sku_id"] if matched_sku else "SKU-1002",
        "sku_name": matched_sku["sku_name"] if matched_sku else "",
        "qty": round(qty, 1),
        "due_date": due_date,
        "confidence": conf,
        "extract_mode": extract_mode,
        "filename": filename,
        "excerpt": text[:240],
    }
