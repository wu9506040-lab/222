"""产销事件自然语言意图解析器（低耦合底座模块，消除 sandbox_engine <-> simulator 互引）。"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Shanghai")

FACTORY_WORDS = ("停机", "检修", "故障", "坏了", "停产", "停线", "设备", "维修", "保养", "抢修", "停电", "趴窝")
INSERT_WORDS = ("插单", "急单", "加急", "补排", "追加订单", "紧急订单", "临时要", "加单", "加一单", "临时加单", "临时订单", "要货")
MATERIAL_WORDS = ("内托", "包材", "原料", "物料", "延迟", "晚到", "缺料", "断料", "延误", "到货推迟")
MARKET_WORDS = ("大促", "年货", "旺季", "促销", "砍单", "加量", "上调", "下调", "预测", "销量", "需求", "爆单", "活动", "增产", "加产", "扩能", "加班", "双班", "备货", "翻倍")

DEFAULT_EXAMPLES: list[dict[str, str]] = [
    {"id": "ex-insert", "label": "急单插单 · 酥心糖礼盒 500箱", "text": "客户急单 酥心糖礼盒 500箱 下周三要"},
    {"id": "ex-factory", "label": "产线停机 · L4 礼盒线 4h", "text": "L4 礼盒线周四上午停机检修 4 小时"},
    {"id": "ex-market", "label": "大促加量 · 全网需求 +20%", "text": "年货节大促加量 20%，重点备货礼盒品类"},
    {"id": "ex-material", "label": "原料延迟 · 礼盒内托延迟 3 天", "text": "礼盒内托供应商通知到货延迟 3 天"},
]


def now_cst() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")


def _normalize_factory(value: str | None) -> str:
    raw = (value or "").strip()
    return "all" if raw in ("", "all", "全部工厂", "全部") else raw


def _base_date(conn: sqlite3.Connection) -> date:
    row = conn.execute("SELECT as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    try:
        return date.fromisoformat(str(row["as_of_date"])[:10]) if row and row["as_of_date"] else date.today()
    except ValueError:
        return date.today()


def _resolve_sku(conn: sqlite3.Connection, text: str) -> tuple[str, str, str]:
    m = re.search(r"SKU[-_]?(\d{3,4})", text or "", re.I)
    if m:
        sid = f"SKU-{m.group(1)}"
        row = conn.execute("SELECT sku_id, sku_name, main_line FROM skus WHERE sku_id = ?", (sid,)).fetchone()
        if row:
            return str(row["sku_id"]), str(row["sku_name"]), str(row["main_line"] or "")
    for r in conn.execute("SELECT sku_id, sku_name, main_line FROM skus WHERE status != '停产' ORDER BY sku_id").fetchall():
        name = str(r["sku_name"] or "")
        if name and name in (text or ""):
            return str(r["sku_id"]), name, str(r["main_line"] or "")
        core = re.sub(r"[\s\d].*$", "", name)
        if len(core) >= 2 and core in (text or ""):
            return str(r["sku_id"]), name, str(r["main_line"] or "")
    # 常见简称兜底匹配
    alias_pairs = (
        ("喜糖", "SKU-1012"), ("酥心糖礼盒", "SKU-1002"), ("酥心糖", "SKU-1002"), ("坚果礼盒", "SKU-1009"),
        ("沙琪玛", "SKU-1001"), ("凤梨酥", "SKU-1003"), ("软糖", "SKU-1004"), ("乳酸菌", "SKU-1005"),
        ("雪梨", "SKU-1006"), ("巧克力派", "SKU-1007"), ("牛肉干", "SKU-1008"), ("花生酥", "SKU-1010"),
        ("芝麻糊", "SKU-1011"), ("曲奇", "SKU-1013"), ("芒果干", "SKU-1014"),
    )
    for alias, sid in alias_pairs:
        if alias in (text or ""):
            row = conn.execute("SELECT sku_id, sku_name, main_line FROM skus WHERE sku_id = ?", (sid,)).fetchone()
            if row:
                return str(row["sku_id"]), str(row["sku_name"]), str(row["main_line"] or "")
    return "", "", ""


def _resolve_line(conn: sqlite3.Connection, text: str) -> tuple[str, str]:
    m = re.search(r"L(\d+)", text or "", re.I)
    if not m:
        m = re.search(r"([0-9]+)\s*号(?:产)?线", text or "")
    if m:
        code = f"L{m.group(1)}"
        row = conn.execute("SELECT line_code, line_name FROM production_lines WHERE line_code = ?", (code,)).fetchone()
        if row:
            return str(row["line_code"]), str(row["line_name"] or code)
    for r in conn.execute("SELECT line_code, line_name FROM production_lines ORDER BY line_code").fetchall():
        lname = str(r["line_name"] or "")
        short = re.sub(r"^L\d+\s*", "", lname)
        if (lname and lname in (text or "")) or (len(short) >= 2 and short in (text or "")):
            return str(r["line_code"]), lname
    return "", ""


def _resolve_material(conn: sqlite3.Connection, text: str) -> tuple[str, str]:
    m = re.search(r"\bM[-_]?(\d{3})\b", text or "", re.I)
    if m:
        mc = f"M-{m.group(1)}"
        row = conn.execute("SELECT material_id, material_name FROM materials WHERE material_id = ?", (mc,)).fetchone()
        if row:
            return str(row["material_id"]), str(row["material_name"] or mc)
    for r in conn.execute("SELECT material_id, material_name FROM materials ORDER BY material_id").fetchall():
        mname = str(r["material_name"] or "")
        if mname and any(tok in (text or "") for tok in (mname, mname[:4]) if len(tok) >= 2):
            return str(r["material_id"]), mname
    if "内托" in (text or "") or "礼盒" in (text or ""):
        row = conn.execute(
            "SELECT material_id, material_name FROM materials WHERE material_name LIKE '%内托%' OR material_name LIKE '%礼盒%' LIMIT 1"
        ).fetchone()
        if row:
            return str(row["material_id"]), str(row["material_name"])
    return "", ""


def _resolve_hours(text: str) -> float:
    t = text or ""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:h|小时|个小时)", t, re.I)
    if m:
        return max(1.0, min(48.0, float(m.group(1))))
    if "半天" in t or "一上午" in t or "一下午" in t:
        return 4.0
    m_day = re.search(r"([1-3]|一|两|二)\s*(?:整)?天", t)
    if m_day and any(w in t for w in FACTORY_WORDS):
        d_map = {"一": 1, "两": 2, "二": 2}
        days = d_map.get(m_day.group(1), int(m_day.group(1)) if m_day.group(1).isdigit() else 1)
        return float(min(24, days * 8))
    return 0.0


def _resolve_delay_days(text: str) -> int:
    m = re.search(r"(\d{1,2})\s*(?:天|日)", text or "")
    if m:
        return max(1, min(30, int(m.group(1))))
    return 0


def _resolve_qty(text: str) -> float:
    cleaned = re.sub(r"SKU[-\s]?\d+", " ", text or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", " ", cleaned)
    cleaned = re.sub(r"L\d+", " ", cleaned, flags=re.IGNORECASE)
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(?:箱|件|个|盒|袋)", cleaned)
    if m:
        return float(m.group(1).replace(",", ""))
    return 0.0


def _resolve_pct(text: str) -> float:
    m = re.search(r"([+\-]?\d+(?:\.\d+)?)\s*%", text or "")
    if not m:
        return 0.0
    val = float(m.group(1))
    if any(w in (text or "") for w in ("下调", "减少", "砍单", "下滑", "降低")) and val > 0:
        val = -val
    return max(-60.0, min(80.0, val))


def _resolve_date(conn: sqlite3.Connection, text: str) -> str:
    t = text or ""
    base_d = _base_date(conn)
    m = re.search(r"(\d{1,2})\s*(?:天|日)后", t)
    if m:
        return (base_d + timedelta(days=int(m.group(1)))).isoformat()
    if "后天" in t:
        return (base_d + timedelta(days=2)).isoformat()
    if "明天" in t or "明日" in t:
        return (base_d + timedelta(days=1)).isoformat()
    if "今天" in t or "今日" in t:
        return base_d.isoformat()
    m = re.search(r"(下|本|这)?\s*周([一二三四五六日天])", t)
    if m:
        wd_map = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
        wd = wd_map.get(m.group(2), 0)
        if wd:
            monday = base_d - timedelta(days=base_d.weekday())
            if m.group(1) == "下":
                monday = monday + timedelta(days=7)
            elif m.group(1) not in ("本", "这"):
                cand = monday + timedelta(days=wd - 1)
                if cand < base_d:
                    monday = monday + timedelta(days=7)
            return (monday + timedelta(days=wd - 1)).isoformat()
    m = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})", t)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.search(r"(\d{1,2})\s*[-/月]\s*(\d{1,2})", t)
    if m:
        mo, dd = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12 and 1 <= dd <= 31:
            cand = date(base_d.year, mo, dd)
            if cand < base_d:
                cand = date(base_d.year + 1, mo, dd)
            return cand.isoformat()
    return ""


def _options_meta(conn: sqlite3.Connection) -> dict[str, Any]:
    skus = [
        {"sku_id": str(r["sku_id"]), "sku_name": str(r["sku_name"]), "main_line": str(r["main_line"] or "")}
        for r in conn.execute("SELECT sku_id, sku_name, main_line FROM skus WHERE status != '停产' ORDER BY sku_id").fetchall()
    ]
    lines = [
        {"line_code": str(r["line_code"]), "line_name": str(r["line_name"] or r["line_code"])}
        for r in conn.execute("SELECT line_code, line_name FROM production_lines ORDER BY line_code").fetchall()
    ]
    materials = [
        {"material_code": str(r["material_id"]), "material_name": str(r["material_name"] or r["material_id"])}
        for r in conn.execute("SELECT material_id, material_name FROM materials ORDER BY material_id").fetchall()
    ]
    return {"skus": skus, "lines": lines, "materials": materials}


def _parse_intent_rules(conn: sqlite3.Connection, text: str) -> dict[str, Any] | None:
    """高置信规则解析器：仅识别明确业务场景，听不懂的闲聊返回 None（绝不乱兜底 -15%）。"""
    t = (text or "").strip()
    if not t:
        return None

    hit_mat = any(w in t for w in MATERIAL_WORDS)
    hit_fac = any(w in t for w in FACTORY_WORDS)
    hit_ins = any(w in t for w in INSERT_WORDS)
    hit_mkt = any(w in t for w in MARKET_WORDS)

    sku_id, sku_name, sku_line = _resolve_sku(conn, t)
    line_code, line_name = _resolve_line(conn, t)
    mat_code, mat_name = _resolve_material(conn, t)
    qty = _resolve_qty(t)
    pct = _resolve_pct(t)
    hours = _resolve_hours(t)
    delay_days = _resolve_delay_days(t)
    target_date = _resolve_date(conn, t) or (_base_date(conn) + timedelta(days=5)).isoformat()

    # 1) 原料/包材延迟
    if hit_mat and (mat_code or delay_days > 0 or any(k in t for k in ("内托", "包材", "原料", "物料"))):
        if not mat_code:
            first_m = conn.execute("SELECT material_id, material_name FROM materials ORDER BY material_id LIMIT 1").fetchone()
            mat_code = str(first_m["material_id"]) if first_m else "M-003"
            mat_name = str(first_m["material_name"]) if first_m else "礼盒内托"
        return {
            "event_type": "material",
            "sku_id": sku_id or "SKU-1002",
            "sku_name": sku_name or "酥心糖礼盒 500g",
            "line_code": line_code or "L4",
            "line_name": line_name or "L4 礼盒线",
            "material_code": mat_code,
            "material_name": mat_name,
            "qty": 0.0,
            "pct": 0.0,
            "hours": 0.0,
            "delay_days": delay_days or 3,
            "target_date": target_date,
            "note": t[:160],
        }

    # 2) 产线停机/检修
    if hit_fac or (line_code and hours > 0):
        if not line_code:
            line_code, line_name = "L4", "L4 礼盒线"
        return {
            "event_type": "factory",
            "sku_id": sku_id or "",
            "sku_name": sku_name or "",
            "line_code": line_code,
            "line_name": line_name or line_code,
            "material_code": "",
            "material_name": "",
            "qty": 0.0,
            "pct": 0.0,
            "hours": hours or 4.0,
            "delay_days": 0,
            "target_date": target_date,
            "note": t[:160],
        }

    # 3) 急单/插单
    if hit_ins or (sku_id and qty > 0):
        if not sku_id:
            sku_id, sku_name, sku_line = "SKU-1002", "酥心糖礼盒 500g", "L4"
        if not line_code and sku_line:
            line_code = sku_line
            lrow = conn.execute("SELECT line_name FROM production_lines WHERE line_code = ?", (line_code,)).fetchone()
            line_name = str(lrow["line_name"]) if lrow else line_code
        return {
            "event_type": "insert",
            "sku_id": sku_id,
            "sku_name": sku_name or sku_id,
            "line_code": line_code or "L4",
            "line_name": line_name or "L4 礼盒线",
            "material_code": "",
            "material_name": "",
            "qty": qty or 500.0,
            "pct": 0.0,
            "hours": 0.0,
            "delay_days": 0,
            "target_date": target_date,
            "note": t[:160],
        }

    # 4) 市场大促 / 需求调整 / 增产扩能 / 加班加产
    if hit_mkt and (pct != 0.0 or hours > 0 or qty > 0 or any(w in t for w in ("大促", "加量", "上调", "下调", "砍单", "爆单", "旺季", "促销", "增产", "加产", "扩能", "加班", "双班", "备货", "翻倍"))):
        if pct == 0.0:
            if "翻倍" in t:
                pct = 50.0
            elif any(w in t for w in ("下调", "减少", "砍单", "下滑")):
                pct = -15.0
            elif any(w in t for w in ("增产", "加产", "扩能", "加班", "双班")):
                pct = 15.0 if hours <= 4 else 25.0
            else:
                pct = 20.0
        return {
            "event_type": "market",
            "sku_id": sku_id,
            "sku_name": sku_name,
            "line_code": line_code or sku_line or "L4",
            "line_name": line_name or "L4 礼盒线",
            "material_code": "",
            "material_name": "",
            "qty": qty,
            "pct": pct,
            "hours": hours,
            "delay_days": 0,
            "target_date": target_date,
            "note": t[:160],
        }

    return None


