"""v14.2 多行业可插拔情报雷达（自动聚合 RSS + 行业包动态相关性过滤 + 去重 + 风险研判 + 量化影响）。

安全红线：本服务只写 industry_intel_items / industry_intel_batches 两张情报缓存表，
绝不触碰预测基线、共识、工单、排程或主数据；任何情报要影响计划都必须由用户
手动勾选 → 带入事件篮子 → 点击综合推演 → 确认转正。
"""

from __future__ import annotations

import difflib
import hashlib
import html
import json
import logging
import re
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

_LOG = logging.getLogger(__name__)

CST = ZoneInfo("Asia/Shanghai")
HTTP_TIMEOUT_SEC = 6.0
TTL_MINUTES = 30
MAX_ITEMS = 40
_REFRESH_LOCK = threading.Lock()

RSS_QUERIES: list[tuple[str, str]] = [
    ("原料价格", "食品饮料 原料 涨价 成本"),
    ("原料价格", "白砂糖 面粉 棕榈油 奶粉 价格上涨"),
    ("冷链物流", "冷链物流 食品 运输 受阻"),
    ("冷链物流", "寒潮 台风 暴雨 物流 停运 民生"),
    ("政策监管", "食品安全 监管 政策 标准"),
    ("政策监管", "食品 抽检 标签 新规"),
    ("节令消费", "春节 年货 食品 消费 动销"),
    ("竞品动态", "饮料 零食 烘焙 新品 降价 促销"),
]

CORE_KEYWORDS = [
    "食品", "饮料", "饮品", "零食", "糖果", "糕点", "烘焙", "饼干", "坚果", "乳制", "奶粉",
    "快消", "年货", "春节", "中秋", "端午", "冷链", "白砂糖", "食糖", "面粉", "棕榈油",
    "礼盒", "调味", "预制菜", "果汁", "方便面", "黄油", "可可", "食品添加剂", "商超",
    "动销", "食安", "食品安全", "茶饮", "咖啡", "罐头", "肉制品", "粮油", "包装膜", "瓶坯",
    "休闲食品", "烘焙食品", "年夜饭", "消费市场",
]
FOOD_STRONG = {"食品", "饮料", "饮品", "零食", "糖果", "糕点", "烘焙", "快消", "年货", "冷链", "礼盒", "休闲食品", "乳制", "食安"}

RISK_RED_WORDS = ["暴涨", "飙升", "断供", "停产", "停运", "封路", "大面积", "紧急", "暴跌", "召回", "暴雷", "禁令", "极端天气", "一级响应", "严重短缺", "抢购", "缺货"]
RISK_ORANGE_WORDS = ["涨价", "上涨", "成本上升", "延迟", "受阻", "限产", "抽检不合格", "新规", "关税", "反倾销", "降价", "大促", "寒潮", "高温", "暴雨", "台风", "预警", "承压", "下滑", "紧缺", "提价"]
RISK_YELLOW_WORDS = ["关注", "波动", "调整", "监管", "标准", "趋势", "消费", "促销", "新品", "竞争"]
POSITIVE_WORDS = ["回暖", "增长", "利好", "旺季", "热销", "复苏", "突破", "提振", "上涨"]


class IntelFetchError(RuntimeError):
    pass


def _now_cst() -> datetime:
    return datetime.now(CST)


def _fmt_dt(dt: datetime | None = None) -> str:
    return (dt or _now_cst()).strftime("%Y-%m-%d %H:%M:%S")


def ensure_tables(conn: Any) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS industry_intel_items (
            item_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            source_name TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            published_at TEXT NOT NULL DEFAULT '',
            fetched_at TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            risk_level TEXT NOT NULL DEFAULT 'yellow',
            risk_label TEXT NOT NULL DEFAULT '一般关注',
            relevance_score REAL DEFAULT 0.0,
            quant_impact_json TEXT NOT NULL DEFAULT '{}',
            sandbox_preset_json TEXT NOT NULL DEFAULT '{}',
            tags_json TEXT NOT NULL DEFAULT '[]',
            dedupe_key TEXT NOT NULL DEFAULT '',
            is_fallback INTEGER NOT NULL DEFAULT 0,
            batch_id TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS industry_intel_batches (
            batch_id TEXT PRIMARY KEY,
            fetched_at TEXT NOT NULL DEFAULT '',
            expires_at TEXT NOT NULL DEFAULT '',
            source_status TEXT NOT NULL DEFAULT 'live',
            source_note TEXT NOT NULL DEFAULT '',
            item_count INTEGER DEFAULT 0,
            red_count INTEGER DEFAULT 0,
            orange_count INTEGER DEFAULT 0,
            pack_id TEXT NOT NULL DEFAULT 'fmcg_food'
        )
        """
    )
    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(industry_intel_batches)").fetchall()}
    if "pack_id" not in cols:
        conn.execute("ALTER TABLE industry_intel_batches ADD COLUMN pack_id TEXT NOT NULL DEFAULT ''")


def _get_active_pack_meta(conn: Any) -> dict[str, Any]:
    default_meta = {
        "pack_id": "fmcg_food",
        "pack_label": "食品饮料快消",
        "pack_short_label": "食品快消",
        "radar_title": "行业情报雷达 · 食品饮料快消",
        "radar_subtitle": "原料价格、冷链物流、食品安全监管与节令消费异动",
        "intel_queries": list(RSS_QUERIES),
        "intel_keywords": list(CORE_KEYWORDS),
        "base_unit": "箱",
    }
    if conn is None:
        return default_meta
    try:
        from backend.app.core.industry_packs import get_platform_capabilities

        cfg = get_platform_capabilities(conn)
        pack_id = str(cfg.get("active_pack_id") or "fmcg_food")
        pack_label = str(cfg.get("pack_label") or default_meta["pack_label"])
        pack_short = str(cfg.get("pack_short_label") or pack_label)
        term = cfg.get("terminology") or {}
        subtitle = str(term.get("intel_radar_subtitle") or cfg.get("radar_subtitle") or default_meta["radar_subtitle"])
        queries = [(str(a), str(b)) for a, b in (cfg.get("intel_queries") or [])] or list(RSS_QUERIES)
        kws = [str(k).strip() for k in (cfg.get("intel_keywords") or []) if str(k).strip()]
        if pack_id == "fmcg_food":
            kws = list(dict.fromkeys(kws + CORE_KEYWORDS))
        base_unit = str((cfg.get("uom") or {}).get("base_unit") or (cfg.get("uom") or {}).get("base_uom") or "箱")
        return {
            "pack_id": pack_id,
            "pack_label": pack_label,
            "pack_short_label": pack_short,
            "radar_title": f"行业情报雷达 · {pack_label}",
            "radar_subtitle": subtitle,
            "intel_queries": queries,
            "intel_keywords": kws or list(CORE_KEYWORDS),
            "base_unit": base_unit,
        }
    except Exception:
        return default_meta


def _strip_html(text: str) -> str:
    s = re.sub(r"<[^>]+>", " ", str(text or ""))
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _clean_title(title: str) -> tuple[str, str]:
    """去掉 Google News 标题尾部 ' - 来源'，拆出可能的来源名。"""
    raw = _strip_html(title)
    m = re.match(r"^(.*?)\s+[-–—]\s+([^\-–—]{2,24})$", raw)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return raw, ""


def _parse_pub_date(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return _fmt_dt()
    try:
        dt = parsedate_to_datetime(txt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CST).strftime("%Y-%m-%d %H:%M:%S")
    except Exception as exc:
        _LOG.warning("_parse_pub_date rfc2822 parse failed for %r: %s", txt, exc)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(txt[:19], fmt).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            continue
    return _fmt_dt()


def _fetch_rss(query: str, *, provider: str = "google") -> list[dict[str, Any]]:
    if provider == "google":
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": query, "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans"}
        )
    else:
        url = "https://www.bing.com/news/search?" + urllib.parse.urlencode({"q": query, "format": "rss", "setlang": "zh-cn"})
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (MTS-IntelRadar/1.0)"})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
            raw = resp.read(1_500_000)
        root = ET.fromstring(raw)
        out: list[dict[str, Any]] = []
        for item in root.iter():
            if not str(item.tag).endswith("item"):
                continue
            title_raw = ""
            link = ""
            desc = ""
            pub = ""
            source = ""
            for child in list(item):
                tag = str(child.tag).split("}")[-1]
                txt = (child.text or "").strip()
                if tag == "title":
                    title_raw = txt
                elif tag == "link":
                    link = txt
                elif tag == "description":
                    desc = txt
                elif tag == "pubDate":
                    pub = txt
                elif tag == "source":
                    source = txt
            title, title_src = _clean_title(title_raw)
            if not title:
                continue
            out.append(
                {
                    "title": title,
                    "link": link,
                    "summary_raw": desc,
                    "pub_date": _parse_pub_date(pub),
                    "source_name": _strip_html(source) or title_src or ("Google News" if provider == "google" else "Bing News"),
                }
            )
        return out
    except Exception as exc:  # noqa: BLE001
        raise IntelFetchError(f"RSS 抓取失败：{type(exc).__name__}") from exc


def _normalize_title(title: str) -> str:
    s = re.sub(r"^【[^】]*】", "", str(title or ""))
    s = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", s)
    return s.lower()


def _relevance(text: str, extra_keywords: list[str] | None = None) -> float:
    kws = list(extra_keywords) if extra_keywords else CORE_KEYWORDS
    hits = sum(1 for k in kws if k in text)
    if hits == 0:
        return 0.0
    strong_hits = sum(1 for k in FOOD_STRONG if k in text) if not extra_keywords else min(hits, 2)
    score = 0.25 + min(0.45, hits * 0.08) + min(0.2, strong_hits * 0.1)
    if any(w in text for w in RISK_RED_WORDS + RISK_ORANGE_WORDS):
        score += 0.1
    return round(min(1.0, score), 2)


def _match_categories(text: str, pack_id: str = "fmcg_food") -> list[str]:
    if pack_id == "discrete_mfg":
        cats: list[str] = []
        if any(k in text for k in ["芯片", "半导体", "MCU", "IC", "PCB", "电容", "元器件", "模组", "传感器"]):
            cats.append("核心模组")
        if any(k in text for k in ["铜", "铝", "钢材", "塑料", "结构件", "外壳", "模具", "冲压", "注塑"]):
            cats.append("结构件")
        if any(k in text for k in ["整机", "家电", "电子", "汽配", "装配", "终端", "出口", "关税", "海运", "集装箱"]):
            cats.append("整机装配")
        if any(k in text for k in ["电池", "电源", "电控", "驱动", "逆变"]):
            cats.append("电控电源")
        return list(dict.fromkeys(cats)) or ["核心模组", "结构件", "整机装配"]

    if pack_id == "process_chem":
        cats = []
        if any(k in text for k in ["乙烯", "丙烯", "原油", "石化", "树脂", "单体"]):
            cats.append("通用树脂")
        if any(k in text for k in ["母粒", "色粉", "改性", "注塑", "塑料"]):
            cats.append("改性母粒")
        if any(k in text for k in ["助剂", "溶剂", "涂料", "固化", "稳定剂"]):
            cats.append("功能助剂")
        return list(dict.fromkeys(cats)) or ["通用树脂", "改性母粒", "功能助剂"]

    cats = []
    if any(k in text for k in ["白砂糖", "食糖", "糖价", "面粉", "小麦", "棕榈油", "奶粉", "黄油", "可可", "糖浆", "果浆", "原料", "包材", "纸箱", "包装膜", "瓶坯", "铝罐", "粮油", "大豆", "玉米", "牛肉", "鸡蛋", "添加剂", "成本"]):
        cats.append("糖果")
        cats.append("糕点")
    if any(k in text for k in ["饮料", "饮品", "果汁", "茶饮", "咖啡", "瓶坯", "高温", "热浪"]):
        cats.append("饮料")
    if any(k in text for k in ["礼盒", "年货", "春节", "中秋", "礼品", "礼赠"]):
        cats.append("礼盒")
    if any(k in text for k in ["糕点", "烘焙", "面粉", "面包", "月饼", "饼干"]):
        cats.append("糕点")
    if any(k in text for k in ["糖果", "白砂糖", "甜味", "巧克力", "可可"]):
        cats.append("糖果")
    if any(k in text for k in ["零食", "坚果", "休闲食品", "膨化", "肉制品"]):
        cats.append("零食")
    if any(k in text for k in ["冲调", "燕麦", "麦片", "奶粉", "姜茶", "热饮"]):
        cats.append("冲调")
    out: list[str] = []
    for c in cats:
        if c not in out:
            out.append(c)
    return out or ["礼盒", "糕点", "糖果", "零食"]


def _classify(title: str, summary: str, pack_id: str = "fmcg_food") -> dict[str, Any]:
    text = f"{title} {summary}"
    # 1) 类别：按行业包与语义优先级判定（已修复“物流成本/运费”抢占冷链物流分支的死分支缺陷）
    if pack_id == "discrete_mfg":
        if any(k in text for k in ["海运", "集装箱", "港口", "拥堵", "航线", "空运", "国际物流", "物流", "运费", "运价", "货代"]):
            category = "国际物流"
        elif any(k in text for k in ["芯片", "半导体", "MCU", "IC", "元器件", "PCB", "晶圆", "交期", "缺芯", "断供"]):
            category = "核心器件"
        elif any(k in text for k in ["铜", "铝", "钢材", "工程塑料", "大宗", "原材料", "涨价", "成本上升", "报价"]):
            category = "大宗材料"
        elif any(k in text for k in ["关税", "RoHS", "碳足迹", "出口", "监管", "政策", "标准", "合规", "新规", "反倾销"]):
            category = "合规政策"
        else:
            category = "市场需求"
    elif pack_id == "process_chem":
        if any(k in text for k in ["危化", "物流", "运输", "运费", "运价", "限行", "槽车", "港口"]):
            category = "危化物流"
        elif any(k in text for k in ["环保", "限产", "能耗", "双控", "安全", "检修", "政策", "监管", "新规"]):
            category = "环保安全"
        elif any(k in text for k in ["原油", "乙烯", "树脂", "单体", "石化", "化工", "原料", "涨价", "成本", "报价"]):
            category = "石化原料"
        else:
            category = "市场需求"
    else:
        if any(k in text for k in ["冷链", "物流", "运费", "运价", "港口", "海运", "公路运输", "仓储", "封路", "快递", "货车", "运输受阻", "拥堵"]):
            category = "冷链物流"
        elif any(k in text for k in ["白砂糖", "糖价", "面粉价格", "棕榈油", "原料涨价", "原材料", "涨价函", "成本上涨", "包装材料", "包材涨价", "奶粉价格", "黄油价格", "可可价格", "粮油价格", "原料"]):
            category = "原料价格"
        elif any(k in text for k in ["监管", "政策", "国标", "国家标准", "抽检", "食品安全", "添加剂", "标签", "关税", "反倾销", "禁售", "处罚", "召回", "新规", "条例", "办法"]):
            category = "政策监管"
        elif any(k in text for k in ["竞品", "新品", "降价", "促销", "联名", "竞争对手", "抢占", "铺货", "品牌方"]):
            category = "竞品动态"
        else:
            category = "节令消费"

    red_hits = [w for w in RISK_RED_WORDS if w in text]
    orange_hits = [w for w in RISK_ORANGE_WORDS if w in text]
    yellow_hits = [w for w in RISK_YELLOW_WORDS if w in text]
    positive_hits = [w for w in POSITIVE_WORDS if w in text]
    high_impact_cats = ("原料价格", "冷链物流", "政策监管", "核心器件", "大宗材料", "国际物流", "合规政策", "石化原料", "危化物流", "环保安全")
    # 判定风险等级
    if red_hits and (category in high_impact_cats or len(red_hits) >= 2):
        risk = "red"
    elif category in high_impact_cats and (orange_hits or red_hits):
        risk = "orange"
    elif category in ("节令消费", "竞品动态", "市场需求") and (orange_hits or red_hits):
        risk = "orange" if any(w in text for w in ["寒潮", "高温", "暴雨", "台风", "预警", "降价", "大促", "涨价", "下滑", "紧缺"]) else "yellow"
    elif positive_hits and not red_hits:
        risk = "low"
    elif orange_hits:
        risk = "orange"
    elif yellow_hits:
        risk = "yellow"
    else:
        risk = "yellow"
    risk_labels = {"red": "红色预警", "orange": "橙色关注", "yellow": "一般关注", "low": "正向信号"}
    return {
        "category": category,
        "risk_level": risk,
        "risk_label": risk_labels[risk],
        "text": text,
        "risk_hits": list(dict.fromkeys(red_hits + orange_hits))[:5],
        "affected_categories": _match_categories(text, pack_id=pack_id),
    }


def _build_quant_and_preset(
    title: str,
    summary: str,
    info: dict[str, Any],
    pack_id: str = "fmcg_food",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """确定性量化影响测算 + 可编辑的沙箱带入预设（透明依据，仅核算成本/交期/需求/交付影响）。"""
    text = info["text"]
    cat = info["category"]
    affected = info["affected_categories"]
    risk = info["risk_level"]
    negative_price = any(k in text for k in ["下跌", "回落", "降价", "下调", "走弱"])
    is_extreme = any(w in text for w in RISK_RED_WORDS)

    if cat in ("原料价格", "大宗材料", "石化原料"):
        if negative_price:
            pct_low, pct_high, direction = 2.0, 4.0, "cost_down"
        elif is_extreme:
            pct_low, pct_high, direction = 4.0, 8.0, "cost_up"
        elif risk in ("red", "orange"):
            pct_low, pct_high, direction = 3.0, 6.0, "cost_up"
        else:
            pct_low, pct_high, direction = 1.5, 3.0, "cost_up"
        mid = round((pct_low + pct_high) / 2, 1)
        sign = -1 if direction == "cost_down" else 1
        unit_cost_low = round(pct_low * 0.35, 1)
        unit_cost_high = round(pct_high * 0.35, 1)
        quant = {
            "direction": direction,
            "direction_label": "采购成本下降" if direction == "cost_down" else "采购成本上升",
            "metric": "采购单价 / 单位制造成本",
            "pct_low": pct_low,
            "pct_high": pct_high,
            "cost_impact_pct_low": unit_cost_low,
            "cost_impact_pct_high": unit_cost_high,
            "profit_impact_note": f"预计采购价 {sign * pct_low:+.1f}% ~ {sign * pct_high:+.1f}%，单位制造成本变动约 {sign * unit_cost_low:+g}% ~ {sign * unit_cost_high:+g}%",
            "affected_categories": affected,
            "horizon_weeks": 4,
            "confidence": 76 if risk in ("red", "orange") else 58,
            "basis": f"按直接材料成本占比约 35% 估算：原料价格 {sign * pct_low:+.0f}%~{sign * pct_high:+.0f}% → 单位制造成本变动约 {sign * unit_cost_low:+.1f}%~{sign * unit_cost_high:+.1f}%（确定性规则估算，供研判参考）",
        }
        preset = {
            "factor_type": "cost",
            "factor_label": f"{cat} {sign * mid:+.1f}%",
            "summary": f"成本冲击 · {'/'.join(affected)} · {sign * mid:+.1f}% · 4 周",
            "params": {
                "factor_type": "cost",
                "scope_type": "category",
                "categories": affected,
                "cost_shock_pct": round(sign * mid, 1),
                "weeks_count": 4,
            },
            "interpretation_basis": quant["basis"],
            "confidence": 0.72,
            "warnings": ["量化幅度为规则测算，可在篮子中编辑调整；材料价格实际传导存在滞后"],
        }
        return quant, preset

    if cat in ("冷链物流", "国际物流", "危化物流", "核心器件"):
        delay_days = 5 if (cat == "核心器件" and is_extreme) else (4 if is_extreme else (3 if risk == "orange" else 2))
        otd_low, otd_high = (6, 12) if is_extreme else ((3, 8) if risk == "orange" else (2, 4))
        supply_subject = "核心元器件/芯片" if cat == "核心器件" else ("海运关键来料" if cat == "国际物流" else ("危化原料槽车" if cat == "危化物流" else "关键包材/冷链物资"))
        quant = {
            "direction": "supply_delay",
            "direction_label": "来料交期拉长 / 齐套承压" if cat == "核心器件" else "交付/到货受阻",
            "metric": "到货延迟 / 订单准时率 OTIF",
            "delay_days_low": max(1, delay_days - 1),
            "delay_days_high": delay_days,
            "otd_risk_pt_low": otd_low,
            "otd_risk_pt_high": otd_high,
            "profit_impact_note": f"预计{supply_subject}到货延迟 {max(1, delay_days - 1)}~{delay_days} 天，OTIF 准时交付承压约 {otd_low}~{otd_high}pt",
            "affected_categories": affected,
            "horizon_weeks": 3 if cat == "核心器件" else 2,
            "confidence": 72 if risk in ("red", "orange") else 56,
            "basis": f"按供应受阻折算为{supply_subject}到货延迟 {delay_days} 天 + 采购/物流附加成本约 +2%，用于沙箱压力测试（不直接改写正式排程）",
        }
        preset = {
            "factor_type": "supply",
            "factor_label": f"{cat} · 到货延迟 {delay_days} 天",
            "summary": f"{supply_subject}延迟 {delay_days} 天 · 物流/采购成本 +2% · {'/'.join(affected)}",
            "params": {
                "factor_type": "supply",
                "scope_type": "category",
                "categories": affected,
                "material_id": "",
                "delay_days": delay_days,
                "cost_shock_pct": 2.0,
                "weeks_count": 3 if cat == "核心器件" else 2,
            },
            "interpretation_basis": quant["basis"],
            "confidence": 0.68,
            "warnings": [f"默认按{supply_subject}到货延迟 {delay_days} 天测算，可在沙箱事件篮子中指定具体物料编码或调整天数"],
        }
        return quant, preset

    if cat in ("政策监管", "合规政策", "环保安全"):
        if any(k in text for k in ["抽检", "不合格", "召回", "超标", "检出", "通报", "下架", "风险预警"]):
            pct_low, pct_high = (-4.8, -1.6) if risk in ("red", "orange") else (-3.0, -1.0)
            pt_low, pt_high = (0.6, 1.6) if risk in ("red", "orange") else (0.3, 0.9)
            conf = 72 if risk in ("red", "orange") else 64
            dir_label = "质检抽检舆情 / 动销承压"
            note = f"抽检/舆情波及同品类终端出货约 {pct_low:+.1f}% ~ {pct_high:+.1f}%，质检与退换处置成本上升 {pt_low}~{pt_high}%"
            basis = "按质量抽检通报对同类目渠道口碑与复购的短期冲击折算，建议核查自有批次质检留样"
            horizon_w = 3
        elif any(k in text for k in ["关税", "RoHS", "碳足迹", "出口", "限产", "能耗", "双控"]):
            pct_low, pct_high = (-3.5, -1.2) if risk in ("red", "orange") else (-2.0, -0.6)
            pt_low, pt_high = (0.8, 2.0) if risk in ("red", "orange") else (0.4, 1.0)
            conf = 68 if risk in ("red", "orange") else 60
            dir_label = "出口合规 / 限产窗口承压"
            note = f"新规或限产窗口影响排产与出货节奏约 {pct_low:+.1f}% ~ {pct_high:+.1f}%，合规与替代认证成本上升 {pt_low}~{pt_high}%"
            basis = "按关税、环保限产或认证合规新规对交期、产能利用率及合规成本的中期影响折算"
            horizon_w = 4
        elif any(k in text for k in ["委托生产", "代工", "贴牌", "生产许可", "准入", "新规", "办法"]):
            pct_low, pct_high = (-2.8, -0.8) if risk in ("red", "orange") else (-1.8, -0.5)
            pt_low, pt_high = (0.5, 1.3) if risk in ("red", "orange") else (0.3, 0.8)
            conf = 67 if risk in ("red", "orange") else 60
            dir_label = "准入合规新规 / 产供整改"
            note = f"合规整改期渠道铺货放缓约 {pct_low:+.1f}% ~ {pct_high:+.1f}%，审核与产线合规成本上升 {pt_low}~{pt_high}%"
            basis = "按委托生产及准入新规对代工衔接、审核周期与合规成本的中期影响折算"
            horizon_w = 6
        elif any(k in text for k in ["标签", "生产日期", "保质期", "标识", "包装", "配料表", "营养成分"]):
            pct_low, pct_high = (-1.8, -0.4) if risk in ("red", "orange") else (-1.2, -0.3)
            pt_low, pt_high = (0.3, 0.8) if risk in ("red", "orange") else (0.2, 0.5)
            conf = 64 if risk in ("red", "orange") else 58
            dir_label = "标识包装规范 / 包材切换"
            note = f"标签/标识合规切换短期扰动出货约 {pct_low:+.1f}% ~ {pct_high:+.1f}%，旧包材替换增加单位成本 {pt_low}~{pt_high}%"
            basis = "按标签标识规范对旧版包材消化与切版节奏的实务影响折算"
            horizon_w = 4
        else:
            pct_low, pct_high = (-2.4, -0.6) if risk in ("red", "orange") else (-1.5, -0.4)
            pt_low, pt_high = (0.2, 0.7) if risk in ("red", "orange") else (0.1, 0.4)
            conf = 59 if risk in ("red", "orange") else 54
            dir_label = "行业监管动态 / 保守观望"
            note = f"政策落地窗口相关品类需求波动约 {pct_low:+.1f}% ~ {pct_high:+.1f}%，合规适配成本上升 {pt_low}~{pt_high}%"
            basis = "按一般行业监管政策对渠道备货节奏的保守压力折算，需结合原文核实适用范围"
            horizon_w = 4
        mid = round((pct_low + pct_high) / 2, 1)
        quant = {
            "direction": "demand_risk",
            "direction_label": dir_label,
            "metric": "受影响品类需求与合规成本",
            "pct_low": pct_low,
            "pct_high": pct_high,
            "cost_impact_pct_low": pt_low,
            "cost_impact_pct_high": pt_high,
            "profit_impact_note": note,
            "affected_categories": affected,
            "horizon_weeks": horizon_w,
            "confidence": conf,
            "basis": basis,
        }
        preset = {
            "factor_type": "demand",
            "factor_label": f"{dir_label.split('/')[0].strip()} {mid:+.1f}%",
            "summary": f"{cat} · {'/'.join(affected)} · 需求 {mid:+.1f}% · {horizon_w} 周",
            "params": {
                "factor_type": "demand",
                "scope_type": "category",
                "categories": affected,
                "pct": mid,
                "weeks_count": horizon_w,
            },
            "interpretation_basis": quant["basis"],
            "confidence": round(conf / 100.0, 2),
            "warnings": ["政策影响因具体条款而异，请结合原文核实后再决定是否推演"],
        }
        return quant, preset

    if cat == "竞品动态":
        pct_low, pct_high = -7.0, -3.0
        quant = {
            "direction": "demand_risk",
            "direction_label": "竞品分流 / 需求承压",
            "metric": "受影响品类需求",
            "pct_low": pct_low,
            "pct_high": pct_high,
            "cost_impact_pct_low": 0.5,
            "cost_impact_pct_high": 1.5,
            "profit_impact_note": f"竞品动作或分流需求 {pct_low:.0f}%~{pct_high:.0f}%，渠道促销应对费用上升 0.5~1.5%",
            "affected_categories": affected,
            "horizon_weeks": 3,
            "confidence": 60,
            "basis": "按竞品降价/促销/新品铺货对同品类份额的常规冲击区间折算，属于竞争压力情景假设",
        }
        preset = {
            "factor_type": "demand",
            "factor_label": f"竞品分流需求 {pct_low/2+pct_high/2:.1f}%",
            "summary": f"竞品动态 · {'/'.join(affected)} · 需求 -5.0% · 3 周",
            "params": {
                "factor_type": "demand",
                "scope_type": "category",
                "categories": affected,
                "pct": -5.0,
                "weeks_count": 3,
            },
            "interpretation_basis": quant["basis"],
            "confidence": 0.58,
            "warnings": ["竞争冲击幅度取决于自身价格/渠道策略，可在篮子中调整"],
        }
        return quant, preset

    # 节令消费 / 市场需求 / 天气消费异动
    positive = any(k in text for k in ["春节", "年货", "旺季", "回暖", "增长", "大促", "热销", "利好", "消费券", "年节", "复苏", "拉货", "景气"])
    cold = pack_id == "fmcg_food" and any(k in text for k in ["寒潮", "降温", "低温", "冷空气", "雨雪"])
    hot = pack_id == "fmcg_food" and any(k in text for k in ["高温", "热浪", "酷暑"])
    if cold:
        affected = ["饮料"]
        pct = -6.0
        direction = "demand_down"
        label = "低温抑制饮料动销"
        weeks = 2
    elif hot:
        affected = ["饮料", "冲调"]
        pct = 7.0 if "高温" in text or "热浪" in text else 5.0
        direction = "demand_up"
        label = "高温拉动饮品动销"
        weeks = 2
    elif positive:
        pct = 10.0 if any(k in text for k in ["春节", "年货", "旺季", "大促"]) else 6.0
        direction = "demand_up"
        label = "旺季/下游订单需求上行"
        weeks = 4 if any(k in text for k in ["春节", "年货", "旺季"]) else 3
    else:
        pct = -4.0
        direction = "demand_down"
        label = "终端需求走弱承压"
        weeks = 3
    quant = {
        "direction": direction,
        "direction_label": label,
        "metric": "受影响品类需求与排产负荷",
        "pct_low": round(pct * 0.7, 1),
        "pct_high": pct,
        "cost_impact_pct_low": round(abs(pct) * 0.12, 1),
        "cost_impact_pct_high": round(abs(pct) * 0.22, 1),
        "profit_impact_note": f"预计订单需求 {round(pct*0.7,1):+.1f}% ~ {pct:+.1f}%，预计销售额与产线负荷同向变动约 {abs(pct)*0.65:.1f}~{abs(pct)*0.95:.1f}%",
        "affected_categories": affected,
        "horizon_weeks": weeks,
        "confidence": 64,
        "basis": f"按行业需求异动常规弹性折算：需求 {round(pct*0.7,1):+.1f}%~{pct:+.1f}%，用于情景推演；需人工确认适用品类与窗口",
    }
    low = round(pct * 0.7, 1)
    mid = round((low + pct) / 2, 1)
    preset = {
        "factor_type": "demand",
        "factor_label": f"{label} {mid:+.1f}%",
        "summary": f"需求异动 · {'/'.join(affected)} · {mid:+.1f}% · {weeks} 周",
        "params": {
            "factor_type": "demand",
            "scope_type": "category",
            "categories": affected,
            "pct": mid,
            "weeks_count": weeks,
        },
        "interpretation_basis": quant["basis"],
        "confidence": 0.62,
        "warnings": ["资讯中的市场需求影响为行业线索，建议结合自身区域与客户订单在篮子中微调"],
    }
    return quant, preset



def _extract_evidence_quote(title: str, summary: str) -> str:
    """从原文标题/摘要提取最能支撑影响判断的关键原文依据句。"""
    src = (summary or "").strip()
    if src and not src.startswith("（该资讯暂无摘要"):
        parts = [seg.strip() for seg in re.split(r"[。！？；;]", src) if len(seg.strip()) >= 8]
        if parts:
            q = parts[0]
            return (q[:78] + "…") if len(q) > 80 else q
    t = (title or "").strip()
    return (t[:78] + "…") if len(t) > 80 else t


def _try_llm_enrich_quant(
    conn: Any,
    title: str,
    summary: str,
    info: dict[str, Any],
    quant: dict[str, Any],
    preset: dict[str, Any],
    pack_label: str = "食品饮料快消",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """若本机/系统已配置外部 LLM Key，则做轻量语义结构化抽取；无 Key 时零延迟降级本地细化规则。"""
    quant = dict(quant)
    preset = dict(preset)
    quote = _extract_evidence_quote(title, summary)
    quant.setdefault("evidence_quote", quote)
    quant.setdefault("extraction_mode", "local_rule_fallback")
    if conn is None:
        return quant, preset
    try:
        from backend.app.agent.llm_client import chat_json, get_effective_llm_config

        cfg = get_effective_llm_config(conn)
        if not cfg.enabled or not cfg.api_key:
            return quant, preset
        sys_p = (
            f"你是中国{pack_label}行业供应链情报分析师。请基于新闻标题与摘要输出严格 JSON："
            '{"direction_label": "...", "pct_low": -3.0, "pct_high": -1.0, '
            '"profit_impact_note": "...", "evidence_quote": "摘录原文关键短句", '
            '"confidence": 68, "basis": "一句话说明归因逻辑"}。'
            "百分比区间必须克制合理(-25~+25)，禁止编造原文没有的数字。"
        )
        usr_p = f"分类：{info.get('category')} | 品类：{info.get('affected_categories')}\n标题：{title}\n摘要：{summary}"
        res, _src = chat_json(conn, system_prompt=sys_p, user_prompt=usr_p, temperature=0.1, timeout=6.0)
        if isinstance(res, dict) and res.get("profit_impact_note"):
            pl = max(-25.0, min(25.0, float(res.get("pct_low", quant.get("pct_low", -2.0)))))
            ph = max(-25.0, min(25.0, float(res.get("pct_high", quant.get("pct_high", 0.0)))))
            if pl > ph:
                pl, ph = ph, pl
            quant["direction_label"] = str(res.get("direction_label") or quant.get("direction_label"))[:32]
            quant["pct_low"] = round(pl, 1)
            quant["pct_high"] = round(ph, 1)
            quant["profit_impact_note"] = str(res.get("profit_impact_note"))[:140]
            quant["evidence_quote"] = str(res.get("evidence_quote") or quote)[:90]
            quant["confidence"] = int(max(35, min(92, int(res.get("confidence", quant.get("confidence", 65))))))
            if res.get("basis"):
                quant["basis"] = str(res["basis"])[:140]
            quant["extraction_mode"] = "llm_semantic"
            mid = round((pl + ph) / 2.0, 1)
            if isinstance(preset.get("params"), dict) and preset["params"].get("factor_type") == "demand":
                preset["params"]["pct"] = mid
                preset["factor_label"] = f"{quant['direction_label'].split('/')[0].strip()} {mid:+.1f}%"
                preset["confidence"] = round(quant["confidence"] / 100.0, 2)
    except Exception as exc:
        _LOG.warning("llm semantic intel extraction skipped: %s", exc)
    return quant, preset


def _char_bigrams(s: str) -> set[str]:
    t = re.sub(r"[^\u4e00-\u9fa5a-z0-9]", "", (s or "").lower())
    if len(t) < 2:
        return {t} if t else set()
    return {t[i : i + 2] for i in range(len(t) - 1)}


def _to_item(
    entry: dict[str, Any],
    *,
    batch_id: str,
    fetched_at: str,
    idx: int,
    is_fallback: bool = False,
    conn: Any = None,
    extra_keywords: list[str] | None = None,
    pack_id: str = "fmcg_food",
    pack_label: str = "食品饮料快消",
) -> dict[str, Any] | None:
    title = _strip_html(entry.get("title") or "")
    summary = _strip_html(entry.get("summary_raw") or entry.get("summary") or "")
    if len(summary) > 220:
        summary = summary[:218] + "…"
    text = f"{title} {summary}"
    rel = float(
        entry.get("relevance_score")
        if entry.get("relevance_score") is not None
        else _relevance(text, extra_keywords=extra_keywords)
    )
    if not is_fallback and rel < 0.25:
        return None
    info = _classify(title, summary, pack_id=pack_id)
    if is_fallback:
        if entry.get("category"):
            info["category"] = str(entry["category"])
        if entry.get("risk_level"):
            info["risk_level"] = str(entry["risk_level"])
            info["risk_label"] = str(entry.get("risk_label") or {"red": "红色预警", "orange": "橙色关注", "yellow": "一般关注", "low": "正向信号"}.get(info["risk_level"], "一般关注"))
    quant, preset = _build_quant_and_preset(title, summary, info, pack_id=pack_id)
    quant, preset = _try_llm_enrich_quant(conn, title, summary, info, quant, preset, pack_label=pack_label)
    merged_cnt = int(entry.get("merged_sources_count") or 1)
    if merged_cnt > 1:
        quant["merged_sources_count"] = merged_cnt
    published = str(entry.get("published_at") or entry.get("pub_date") or fetched_at)
    url = str(entry.get("source_url") or entry.get("link") or "")
    source_name = str(entry.get("source_name") or ("系统离线样例库" if is_fallback else "公开资讯"))
    tags = list(dict.fromkeys([info["category"], info["risk_label"], *info["affected_categories"]]))
    key_src = _normalize_title(title)[:80] or hashlib.md5(text.encode("utf-8")).hexdigest()[:12]
    item_id = "INT-" + hashlib.md5(f"{key_src}|{published[:10]}|{idx}".encode("utf-8")).hexdigest()[:10].upper()
    return {
        "item_id": item_id,
        "title": title or "未命名行业资讯",
        "summary": summary or "（该资讯暂无摘要，点击标题查看原文）",
        "source_name": source_name,
        "source_url": url,
        "published_at": published,
        "fetched_at": fetched_at,
        "category": info["category"],
        "risk_level": info["risk_level"],
        "risk_label": info["risk_label"],
        "relevance_score": round(rel, 2),
        "quant_impact": quant,
        "sandbox_preset": preset,
        "tags": tags,
        "dedupe_key": key_src,
        "is_fallback": 1 if is_fallback else 0,
        "batch_id": batch_id,
        "risk_hits": info["risk_hits"],
    }


def _dedupe(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同源新闻去重：规范化标题完全相同或相似度 >= 0.82，或原文链接相同。保留发布时间较新者。"""
    ordered = sorted(entries, key=lambda e: str(e.get("published_at") or ""), reverse=True)
    kept: list[dict[str, Any]] = []
    keys: list[str] = []
    urls: set[str] = set()
    for e in ordered:
        url = str(e.get("source_url") or "").split("?")[0].strip()
        if url and url in urls:
            continue
        norm = _normalize_title(e.get("title") or "")
        if not norm:
            continue
        dup = False
        cur_bg = _char_bigrams(norm)
        dup_idx = -1
        for ki, k in enumerate(keys):
            if norm == k:
                dup_idx = ki
                break
            if abs(len(norm) - len(k)) <= 8 and len(norm) >= 8 and len(k) >= 8:
                if difflib.SequenceMatcher(None, norm[:48], k[:48]).ratio() >= 0.82:
                    dup_idx = ki
                    break
            k_bg = _char_bigrams(k)
            if len(cur_bg) >= 6 and len(k_bg) >= 6:
                jacc = len(cur_bg & k_bg) / max(1, len(cur_bg | k_bg))
                if jacc >= 0.52:
                    dup_idx = ki
                    break
        if dup_idx >= 0:
            kept[dup_idx]["merged_sources_count"] = int(kept[dup_idx].get("merged_sources_count") or 1) + 1
            continue
        e = dict(e)
        e.setdefault("merged_sources_count", 1)
        keys.append(norm)
        if url:
            urls.add(url)
        kept.append(e)
    return kept


def _fallback_entries(pack_id: str = "fmcg_food") -> list[dict[str, Any]]:
    now = _fmt_dt()
    if pack_id == "discrete_mfg":
        return [
            {
                "title": "离线样例｜车规与工业级 MCU 芯片交期拉长，核心元器件供应趋紧",
                "summary_raw": "外部资讯源暂不可达，当前展示离散制造/3C电子离线样例：上游晶圆厂排产紧张导致部分主控芯片与功率器件交期拉长 3~5 天，建议核查关键 BOM 齐套与替代料储备。",
                "source_name": "系统离线样例库（非实时新闻）",
                "source_url": "",
                "published_at": now,
                "relevance_score": 0.92,
                "category": "核心器件",
                "risk_level": "red",
                "risk_label": "红色预警",
            },
            {
                "title": "离线样例｜大宗铜价与工业铝材现货报价周环比上涨 4%~6%",
                "summary_raw": "外部资讯源暂不可达，当前展示离散制造/3C电子离线样例：铜箔、铝型材与工程塑料报价上行将抬升结构件与 PCB 采购成本，建议纳入成本冲击沙箱推演。",
                "source_name": "系统离线样例库（非实时新闻）",
                "source_url": "",
                "published_at": now,
                "relevance_score": 0.88,
                "category": "大宗材料",
                "risk_level": "orange",
                "risk_label": "橙色关注",
            },
            {
                "title": "离线样例｜欧美干线海运集装箱运价反弹，华东港口拥堵延迟 2~4 天",
                "summary_raw": "外部资讯源暂不可达，当前展示离散制造/3C电子离线样例：远洋船期波动与港口压港可能影响进口元器件到货及整机出口交付节奏，建议提前锁定备料提前期。",
                "source_name": "系统离线样例库（非实时新闻）",
                "source_url": "",
                "published_at": now,
                "relevance_score": 0.84,
                "category": "国际物流",
                "risk_level": "orange",
                "risk_label": "橙色关注",
            },
            {
                "title": "离线样例｜出口电子产品 RoHS 与碳足迹核算新规进入实施窗口",
                "summary_raw": "外部资讯源暂不可达，当前展示离散制造/3C电子离线样例：合规检测与物料追溯要求趋严，建议提前核查外销整机及电池模组供应商资质清单。",
                "source_name": "系统离线样例库（非实时新闻）",
                "source_url": "",
                "published_at": now,
                "relevance_score": 0.78,
                "category": "合规政策",
                "risk_level": "yellow",
                "risk_label": "一般关注",
            },
            {
                "title": "离线样例｜智能小家电与 3C 配件渠道旺季补货回暖，总装订单景气提升",
                "summary_raw": "外部资讯源暂不可达，当前展示离散制造/3C电子离线样例：下游品牌商拉货节奏加快，建议通过沙箱评估 SMT 与总装产线加班扩产及治具共享负荷。",
                "source_name": "系统离线样例库（非实时新闻）",
                "source_url": "",
                "published_at": now,
                "relevance_score": 0.75,
                "category": "市场需求",
                "risk_level": "low",
                "risk_label": "正向信号",
            },
        ]

    if pack_id == "process_chem":
        return [
            {
                "title": "离线样例｜国际原油震荡上行，乙烯与通用树脂单体报价周环比上涨",
                "summary_raw": "外部资讯源暂不可达，当前展示流程化工离线样例：上游石化单体涨价将直接抬升通用树脂与改性母粒采购成本，建议纳入成本压力情景推演。",
                "source_name": "系统离线样例库（非实时新闻）",
                "source_url": "",
                "published_at": now,
                "relevance_score": 0.9,
                "category": "石化原料",
                "risk_level": "orange",
                "risk_label": "橙色关注",
            },
            {
                "title": "离线样例｜危化品干线运输阶段性限行，部分化工槽车到货延迟 2~3 天",
                "summary_raw": "外部资讯源暂不可达，当前展示流程化工离线样例：危化品运输管控可能拉长溶剂与助剂补库周期，建议提前核对主装置储罐安全水位。",
                "source_name": "系统离线样例库（非实时新闻）",
                "source_url": "",
                "published_at": now,
                "relevance_score": 0.85,
                "category": "危化物流",
                "risk_level": "red",
                "risk_label": "红色预警",
            },
            {
                "title": "离线样例｜化工园区环保能耗双控核查启动，鼓励连续炉次降耗排产",
                "summary_raw": "外部资讯源暂不可达，当前展示流程化工离线样例：建议通过浅到深色批量归集排程减少洗釜频次，降低能耗与废液处理成本。",
                "source_name": "系统离线样例库（非实时新闻）",
                "source_url": "",
                "published_at": now,
                "relevance_score": 0.8,
                "category": "环保安全",
                "risk_level": "orange",
                "risk_label": "橙色关注",
            },
            {
                "title": "离线样例｜下游注塑与汽车材料拉货回暖，改性母粒排产需求上行",
                "summary_raw": "外部资讯源暂不可达，当前展示流程化工离线样例：下游订单景气回升利好连续反应釜产能利用率，建议评估检修窗口避峰安排。",
                "source_name": "系统离线样例库（非实时新闻）",
                "source_url": "",
                "published_at": now,
                "relevance_score": 0.74,
                "category": "市场需求",
                "risk_level": "low",
                "risk_label": "正向信号",
            },
        ]

    return [
        {
            "title": "离线样例｜多家糖企发布调价函，白砂糖现货报价周环比上涨",
            "summary_raw": "外部资讯源暂不可达，当前展示内置离线样例：若白砂糖现货报价上涨 3%~6%，糖果、糕点、饮料等以糖为原料的品类将面临单位采购成本上升压力，建议纳入成本情景评估。",
            "source_name": "系统离线样例库（非实时新闻）",
            "source_url": "",
            "published_at": now,
            "relevance_score": 0.9,
            "category": "原料价格",
            "risk_level": "orange",
            "risk_label": "橙色关注",
        },
        {
            "title": "离线样例｜寒潮蓝色预警：未来一周华南最低温或跌破 8°C",
            "summary_raw": "外部资讯源暂不可达，当前展示内置离线样例：强冷空气南下可能抑制饮料线下动销，同时带动冲调热饮需求，建议关注饮料备货与冷链发运节奏。",
            "source_name": "系统离线样例库（非实时新闻）",
            "source_url": "",
            "published_at": now,
            "relevance_score": 0.85,
            "category": "节令消费",
            "risk_level": "orange",
            "risk_label": "橙色关注",
        },
        {
            "title": "离线样例｜春节年货节启动在即，礼盒与糕点渠道备货进入旺季",
            "summary_raw": "外部资讯源暂不可达，当前展示内置离线样例：年货节备货通常带动礼盒、糕点、糖果需求上行，建议提前核对产能与礼盒包材齐套情况。",
            "source_name": "系统离线样例库（非实时新闻）",
            "source_url": "",
            "published_at": now,
            "relevance_score": 0.8,
            "category": "节令消费",
            "risk_level": "yellow",
            "risk_label": "一般关注",
        },
        {
            "title": "离线样例｜食品安全抽检新规征求意见，标签标识要求趋严",
            "summary_raw": "外部资讯源暂不可达，当前展示内置离线样例：监管标准变化可能增加合规与包装切换成本，短期内相关品类渠道动销存在保守压力。",
            "source_name": "系统离线样例库（非实时新闻）",
            "source_url": "",
            "published_at": now,
            "relevance_score": 0.75,
            "category": "政策监管",
            "risk_level": "orange",
            "risk_label": "橙色关注",
        },
        {
            "title": "离线样例｜冷链运输受雨雪影响，华南部分线路到货延迟",
            "summary_raw": "外部资讯源暂不可达，当前展示内置离线样例：恶劣天气可能导致包材与成品冷链运输延迟 1~3 天，建议关注订单准时交付风险。",
            "source_name": "系统离线样例库（非实时新闻）",
            "source_url": "",
            "published_at": now,
            "relevance_score": 0.72,
            "category": "冷链物流",
            "risk_level": "red",
            "risk_label": "红色预警",
        },
        {
            "title": "离线样例｜饮料旺季消费回暖，渠道补货意愿增强",
            "summary_raw": "外部资讯源暂不可达，当前展示内置离线样例：消费回暖信号利好饮料与冲调品类，建议通过情景推演评估加量后的产能负荷。",
            "source_name": "系统离线样例库（非实时新闻）",
            "source_url": "",
            "published_at": now,
            "relevance_score": 0.68,
            "category": "节令消费",
            "risk_level": "low",
            "risk_label": "正向信号",
        },
    ]


def _seed_fallback_batch(conn: Any, *, pack_id: str = "fmcg_food", pack_label: str = "食品饮料快消") -> dict[str, Any]:
    batch_id = f"FB-{pack_id}-" + _now_cst().strftime("%Y%m%d%H%M%S")
    fetched_at = _fmt_dt()
    items: list[dict[str, Any]] = []
    for idx, e in enumerate(_fallback_entries(pack_id=pack_id)):
        item = _to_item(
            e,
            batch_id=batch_id,
            fetched_at=fetched_at,
            idx=idx,
            is_fallback=True,
            pack_id=pack_id,
            pack_label=pack_label,
        )
        if item is not None:
            items.append(item)
    conn.execute("DELETE FROM industry_intel_items WHERE batch_id LIKE ?", (f"FB-{pack_id}-%",))
    conn.execute("DELETE FROM industry_intel_items WHERE batch_id LIKE 'FB-20%'")
    for it in items:
        _insert_item(conn, it)
    red = sum(1 for i in items if i["risk_level"] == "red")
    orange = sum(1 for i in items if i["risk_level"] == "orange")
    expires = _fmt_dt(_now_cst() + timedelta(minutes=TTL_MINUTES))
    conn.execute("DELETE FROM industry_intel_batches WHERE pack_id = ? AND source_status = 'offline_fallback'", (pack_id,))
    conn.execute("DELETE FROM industry_intel_batches WHERE batch_id LIKE 'FB-20%'")
    note = f"外部资讯源暂不可达，当前展示「{pack_label}」内置离线样例（非实时新闻），仅用于流程演示与研判参考"
    conn.execute(
        """
        INSERT INTO industry_intel_batches
        (batch_id, fetched_at, expires_at, source_status, source_note, item_count, red_count, orange_count, pack_id)
        VALUES (?,?,?,?,?,?,?,?,?)
        """,
        (batch_id, fetched_at, expires, "offline_fallback", note, len(items), red, orange, pack_id),
    )
    return {
        "batch_id": batch_id,
        "pack_id": pack_id,
        "source_status": "offline_fallback",
        "item_count": len(items),
        "red_count": red,
        "orange_count": orange,
        "source_note": note,
    }


def _insert_item(conn: Any, item: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO industry_intel_items
        (item_id, title, summary, source_name, source_url, published_at, fetched_at, category,
         risk_level, risk_label, relevance_score, quant_impact_json, sandbox_preset_json, tags_json,
         dedupe_key, is_fallback, batch_id)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(item_id) DO UPDATE SET
            title=excluded.title, summary=excluded.summary, source_name=excluded.source_name,
            source_url=excluded.source_url, published_at=excluded.published_at, fetched_at=excluded.fetched_at,
            category=excluded.category, risk_level=excluded.risk_level, risk_label=excluded.risk_label,
            relevance_score=excluded.relevance_score, quant_impact_json=excluded.quant_impact_json,
            sandbox_preset_json=excluded.sandbox_preset_json, tags_json=excluded.tags_json,
            dedupe_key=excluded.dedupe_key, is_fallback=excluded.is_fallback, batch_id=excluded.batch_id
        """,
        (
            item["item_id"], item["title"], item["summary"], item["source_name"], item["source_url"],
            item["published_at"], item["fetched_at"], item["category"], item["risk_level"], item["risk_label"],
            item["relevance_score"], json.dumps(item["quant_impact"], ensure_ascii=False),
            json.dumps(item["sandbox_preset"], ensure_ascii=False), json.dumps(item["tags"], ensure_ascii=False),
            item["dedupe_key"], int(item.get("is_fallback") or 0), item["batch_id"],
        ),
    )


def refresh_intel(conn: Any, *, force: bool = False) -> dict[str, Any]:
    """抓取最新行业资讯并写入情报缓存；严格按当前激活行业包的 intel_queries / intel_keywords 过滤与兜底。"""
    ensure_tables(conn)
    pack_meta = _get_active_pack_meta(conn)
    pack_id = pack_meta["pack_id"]
    pack_label = pack_meta["pack_label"]
    active_queries = pack_meta["intel_queries"]
    active_keywords = pack_meta["intel_keywords"]

    with _REFRESH_LOCK:
        latest = conn.execute(
            "SELECT * FROM industry_intel_batches WHERE pack_id = ? AND source_status != 'offline_fallback' ORDER BY fetched_at DESC LIMIT 1",
            (pack_id,),
        ).fetchone()
        if latest is not None and not force and str(latest["expires_at"]) >= _fmt_dt() and str(latest["source_status"]) != "fetch_failed":
            return {"skipped": True, "batch_id": str(latest["batch_id"]), "pack_id": pack_id, "source_status": str(latest["source_status"])}
        entries: list[dict[str, Any]] = []
        errors: list[str] = []

        def run_query(pair: tuple[str, str]) -> list[dict[str, Any]]:
            try:
                return _fetch_rss(pair[1], provider="google")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Google:{pair[0]}:{type(exc).__name__}")
                return []

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(run_query, active_queries))
        for batch in results:
            entries.extend(batch)
        # Google 全部失败时回退 Bing News RSS
        if not entries:
            def run_bing(pair: tuple[str, str]) -> list[dict[str, Any]]:
                try:
                    return _fetch_rss(pair[1], provider="bing")
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"Bing:{pair[0]}:{type(exc).__name__}")
                    return []

            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(run_bing, active_queries[:4]))
            for batch in results:
                entries.extend(batch)

        fetched_at = _fmt_dt()
        batch_id = f"INTB-{pack_id}-" + _now_cst().strftime("%Y%m%d%H%M%S")
        raw_items: list[dict[str, Any]] = []
        for idx, e in enumerate(entries[:120]):
            item = _to_item(
                e,
                batch_id=batch_id,
                fetched_at=fetched_at,
                idx=idx,
                conn=conn,
                extra_keywords=active_keywords,
                pack_id=pack_id,
                pack_label=pack_label,
            )
            if item is not None:
                raw_items.append(item)
        # 去重（按内部字段）
        deduped_input = _dedupe(
            [
                {
                    "title": it["title"],
                    "published_at": it["published_at"],
                    "source_url": it["source_url"],
                    "_item": it,
                }
                for it in raw_items
            ]
        )
        items = [x["_item"] for x in deduped_input][:MAX_ITEMS]
        # 过滤过旧资讯（>45 天）
        cutoff = (_now_cst() - timedelta(days=45)).strftime("%Y-%m-%d %H:%M:%S")
        fresh_items = [it for it in items if str(it["published_at"]) >= cutoff]
        if fresh_items:
            items = fresh_items

        if not items:
            note = f"外部资讯源暂不可达或无有效「{pack_label}」行业资讯" + (f"（{errors[0]}）" if errors else "")
            old_live = conn.execute(
                "SELECT * FROM industry_intel_batches WHERE pack_id = ? AND source_status IN ('live','cached','stale_cache') ORDER BY fetched_at DESC LIMIT 1",
                (pack_id,),
            ).fetchone()
            if old_live is not None:
                # 仅保留同一行业包的上次缓存，绝不跨行业回退到食品缓存
                conn.execute(
                    "UPDATE industry_intel_batches SET expires_at = ?, source_status = 'stale_cache', source_note = ? WHERE batch_id = ?",
                    (_fmt_dt(), note + "；保留上次缓存资讯", str(old_live["batch_id"])),
                )
                return {
                    "skipped": False,
                    "batch_id": str(old_live["batch_id"]),
                    "pack_id": pack_id,
                    "source_status": "stale_cache",
                    "source_note": note + "；保留上次缓存资讯",
                }
            fb = _seed_fallback_batch(conn, pack_id=pack_id, pack_label=pack_label)
            fb["source_note"] = note + "；" + fb["source_note"]
            conn.execute(
                "UPDATE industry_intel_batches SET source_note = ? WHERE batch_id = ?",
                (fb["source_note"], fb.get("batch_id") or ""),
            )
            return fb

        # 写入新批次并清理同行业包旧数据
        for it in items:
            _insert_item(conn, it)
        red = sum(1 for i in items if i["risk_level"] == "red")
        orange = sum(1 for i in items if i["risk_level"] == "orange")
        expires = _fmt_dt(_now_cst() + timedelta(minutes=TTL_MINUTES))
        conn.execute(
            """
            INSERT INTO industry_intel_batches
            (batch_id, fetched_at, expires_at, source_status, source_note, item_count, red_count, orange_count, pack_id)
            VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(batch_id) DO UPDATE SET
                fetched_at=excluded.fetched_at, expires_at=excluded.expires_at,
                source_status=excluded.source_status, source_note=excluded.source_note,
                item_count=excluded.item_count, red_count=excluded.red_count,
                orange_count=excluded.orange_count, pack_id=excluded.pack_id
            """,
            (
                batch_id,
                fetched_at,
                expires,
                "live",
                f"已为「{pack_label}」从公开 RSS 自动聚合 {len(entries)} 条，经行业关键词筛选与去重保留 {len(items)} 条",
                len(items),
                red,
                orange,
                pack_id,
            ),
        )
        conn.execute(
            "DELETE FROM industry_intel_items WHERE batch_id != ? AND batch_id LIKE ?",
            (batch_id, f"INTB-{pack_id}-%"),
        )
        conn.execute("DELETE FROM industry_intel_batches WHERE pack_id = ? AND source_status = 'offline_fallback'", (pack_id,))
        return {
            "skipped": False,
            "batch_id": batch_id,
            "pack_id": pack_id,
            "source_status": "live",
            "item_count": len(items),
            "red_count": red,
            "orange_count": orange,
        }


def _decode_item(row: Any) -> dict[str, Any]:
    d = dict(row)
    for key in ("quant_impact", "sandbox_preset", "tags"):
        src = f"{key}_json"
        try:
            d[key] = json.loads(str(d.pop(src, "{}") if key != "tags" else d.pop(src, "[]")))
        except Exception:
            d[key] = {} if key != "tags" else []
    d["is_fallback"] = bool(d.get("is_fallback"))
    d["id"] = d.get("item_id")
    return d


_ENSURED_INTEL_TABLES = False


def _ensure_tables_once(conn: Any) -> None:
    global _ENSURED_INTEL_TABLES
    if _ENSURED_INTEL_TABLES:
        return
    try:
        ensure_tables(conn)
        _ENSURED_INTEL_TABLES = True
    except Exception as _exc:
        # Never crash read path if another writer holds SQLite lock
        import logging as _logging

        _logging.getLogger(__name__).debug("ensure_tables skipped: %s", _exc)


def get_feed(
    conn: Any,
    *,
    force: bool = False,
    category: str = "",
    risk: str = "",
    limit: int = MAX_ITEMS,
) -> dict[str, Any]:
    """获取当前激活行业包的情报列表与摘要；非强制 GET 优先直读库内缓存，不阻塞外部 RSS 网络请求。"""
    _ensure_tables_once(conn)
    pack_meta = _get_active_pack_meta(conn)
    pack_id = pack_meta["pack_id"]
    pack_label = pack_meta["pack_label"]
    refreshed = None
    try:
        latest = conn.execute(
            """
            SELECT * FROM industry_intel_batches
            WHERE pack_id = ?
            ORDER BY CASE WHEN source_status = 'offline_fallback' THEN 1 ELSE 0 END, fetched_at DESC
            LIMIT 1
            """,
            (pack_id,),
        ).fetchone()
        if force:
            refreshed = refresh_intel(conn, force=True)
        elif latest is None:
            # 首次无数据时直接秒级播种本地兜底批次，避免 GET 阻塞在外部网络超时或锁库
            _seed_fallback_batch(conn, pack_id=pack_id, pack_label=pack_label)
    except Exception as exc:  # noqa: BLE001
        refreshed = {"error": str(exc)}
    latest = conn.execute(
        """
        SELECT * FROM industry_intel_batches
        WHERE pack_id = ?
        ORDER BY CASE WHEN source_status = 'offline_fallback' THEN 1 ELSE 0 END, fetched_at DESC
        LIMIT 1
        """,
        (pack_id,),
    ).fetchone()
    if latest is None:
        _seed_fallback_batch(conn, pack_id=pack_id, pack_label=pack_label)
        latest = conn.execute(
            "SELECT * FROM industry_intel_batches WHERE pack_id = ? ORDER BY fetched_at DESC LIMIT 1",
            (pack_id,),
        ).fetchone()
    batch = dict(latest) if latest is not None else {}
    rows = conn.execute(
        "SELECT * FROM industry_intel_items WHERE batch_id = ? LIMIT ?",
        (str(batch.get("batch_id") or ""), max(1, min(200, int(limit or MAX_ITEMS)) + 100)),
    ).fetchall()
    all_items = [_decode_item(r) for r in rows]
    rank = {"red": 0, "orange": 1, "yellow": 2, "low": 3}
    # 先按发布时间倒序，再按风险等级稳定排序，保证同级内最新在前
    all_items.sort(key=lambda x: str(x.get("published_at") or ""), reverse=True)
    all_items.sort(key=lambda x: rank.get(str(x.get("risk_level")), 9))

    filtered = all_items
    if category:
        filtered = [x for x in filtered if x.get("category") == category]
    if risk:
        filtered = [x for x in filtered if x.get("risk_level") == risk]
    filtered = filtered[: max(1, min(100, int(limit or MAX_ITEMS)))]

    counts = {
        "red": sum(1 for x in all_items if x.get("risk_level") == "red"),
        "orange": sum(1 for x in all_items if x.get("risk_level") == "orange"),
        "yellow": sum(1 for x in all_items if x.get("risk_level") == "yellow"),
        "low": sum(1 for x in all_items if x.get("risk_level") == "low"),
    }
    top_risks = [
        {
            "item_id": x["item_id"], "title": x["title"], "risk_level": x["risk_level"],
            "risk_label": x["risk_label"], "category": x["category"],
            "impact_text": x["quant_impact"].get("profit_impact_note") or x["quant_impact"].get("direction_label") or "",
        }
        for x in all_items
        if x.get("risk_level") in ("red", "orange")
    ][:3]
    categories = sorted({str(x.get("category") or "") for x in all_items if x.get("category")})
    status = str(batch.get("source_status") or "offline_fallback")
    return {
        "items": filtered,
        "active_pack_id": pack_id,
        "pack_label": pack_label,
        "radar_title": pack_meta["radar_title"],
        "radar_subtitle": pack_meta["radar_subtitle"],
        "summary": {
            "total": len(all_items),
            "red_count": counts["red"],
            "orange_count": counts["orange"],
            "yellow_count": counts["yellow"],
            "low_count": counts["low"],
            "attention_count": counts["red"] + counts["orange"],
            "latest_at": str(batch.get("fetched_at") or ""),
            "source_status": status,
            "source_note": str(batch.get("source_note") or ""),
            "is_live": status in ("live", "cached"),
            "top_risks": top_risks,
            "categories": categories,
            "readonly": True,
            "pack_id": pack_id,
            "pack_label": pack_label,
            "radar_title": pack_meta["radar_title"],
            "radar_subtitle": pack_meta["radar_subtitle"],
            "isolation_note": "行业情报仅供研判；浏览或刷新不会改写任何正式预测与排产，需人工勾选带入沙箱并确认才可能生效。",
        },
        "batch_id": str(batch.get("batch_id") or ""),
        "generated_at": _fmt_dt(),
        "refreshed": refreshed,
    }


def get_item(conn: Any, item_id: str) -> dict[str, Any] | None:
    ensure_tables(conn)
    row = conn.execute("SELECT * FROM industry_intel_items WHERE item_id = ?", (item_id,)).fetchone()
    return _decode_item(row) if row is not None else None


def refresh_if_stale(conn: Any) -> dict[str, Any]:
    ensure_tables(conn)
    pack_meta = _get_active_pack_meta(conn)
    pack_id = pack_meta["pack_id"]
    latest = conn.execute(
        "SELECT * FROM industry_intel_batches WHERE pack_id = ? ORDER BY fetched_at DESC LIMIT 1",
        (pack_id,),
    ).fetchone()
    if latest is not None and str(latest["expires_at"]) >= _fmt_dt() and str(latest["source_status"]) != "offline_fallback":
        return {"skipped": True, "pack_id": pack_id, "source_status": str(latest["source_status"])}
    return refresh_intel(conn, force=False)