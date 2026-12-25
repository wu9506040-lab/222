"""v12 多因子事件篮子：输入解析、结构化标签、参数编辑与真实操作生成。

事件篮子同时容纳三类信号：
- manual  用户手输的第一手消息 / 客户反馈 / 内部判断；
- intel   行业情报雷达勾选带入的资讯（原文标题 + 来源 + 量化影响预设）；
- weather 天气抽屉带入的任意地点×日期天气信号（原文摘要 + 品类敏感度预设）。

所有条目保留原始输入（raw_input）与系统解析后的结构化标签（parsed），支持逐条启停、
编辑微调、删除与清空，绝不直接改写正式预测或排产。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from backend.app.services import industry_intel, weather

from backend.app.core import industry_packs as _ip_eb

_FOOD_EB_PACK = _ip_eb.INDUSTRY_PACKS.get("fmcg_food") or {}
CATEGORY_KEYWORDS: dict[str, list[str]] = dict(_FOOD_EB_PACK.get("event_category_keywords") or {})
MATERIAL_KEYWORDS: list[tuple[str, str]] = [
    (str(pair[0]), str(pair[1]))
    for pair in (_FOOD_EB_PACK.get("material_synonyms") or [])
    if isinstance(pair, (list, tuple)) and len(pair) >= 2
]


def get_active_event_keywords(conn: Any) -> tuple[dict[str, list[str]], list[tuple[str, str]]]:
    """动态读取生效行业包的品类关键词与物料同义词（blank/非食品行业零食品泄漏）。"""
    pack = _ip_eb.get_active_pack(conn)
    cats = dict(pack.get("event_category_keywords") or {})
    mats = [
        (str(p[0]), str(p[1]))
        for p in (pack.get("material_synonyms") or [])
        if isinstance(p, (list, tuple)) and len(p) >= 2
    ]
    return cats, mats

CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_to_num(raw: str) -> float | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    if s in CN_NUM:
        return float(CN_NUM[s])
    if "十" in s:
        parts = s.split("十", 1)
        tens = CN_NUM.get(parts[0], 1) if parts[0] else 1
        ones = CN_NUM.get(parts[1], 0) if parts[1] else 0
        return float(tens * 10 + ones)
    return None


def _extract_pct(text: str) -> float | None:
    t = text.replace("％", "%").replace(" ", "")
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*(?:%|个点|个百分点)", t)
    if m:
        raw_num = m.group(1)
        val = float(raw_num)
        if not raw_num.startswith(("+", "-")):
            prefix = t[max(0, m.start() - 6):m.start()]
            if re.search(r"(跌|下降|下滑|减少|少|砍|萎缩|流失|抢走|降|减|低)", prefix) and not re.search(r"(不跌|不降|不少|降温)", prefix):
                val = -abs(val)
        return val
    m = re.search(r"百分之([零一二两三四五六七八九十\d]+)", t)
    if m:
        v = _cn_to_num(m.group(1))
        if v is not None:
            prefix = t[max(0, m.start() - 6):m.start()]
            if re.search(r"(跌|下降|下滑|减少|少|砍|萎缩|流失|抢走|降|减|低)", prefix) and not re.search(r"(不跌|不降|不少|降温)", prefix):
                v = -abs(v)
            return v
    m = re.search(r"([一二两三四五六七八九十\d]+)\s*成", t)
    if m:
        v = _cn_to_num(m.group(1))
        if v is not None:
            return v * 10.0
    if "翻倍" in t or "翻一番" in t:
        return 100.0
    if "腰斩" in t:
        return -50.0
    return None


def _extract_weeks_count(text: str) -> tuple[int, int, str]:
    """返回 (weeks_count, start_offset, note)。"""
    t = text.replace(" ", "")
    weeks = 2
    offset = 0
    m = re.search(r"(\d+|[一二两三四五六七八九十])\s*(?:周|个星期|星期)", t)
    if m:
        v = _cn_to_num(m.group(1))
        if v is not None:
            weeks = int(max(1, min(8, v)))
    elif "本月" in t or "这个月" in t:
        weeks = 3
    elif "下个月" in t or "下月" in t:
        weeks = 4
    elif any(k in t for k in ("春节", "年货", "大促", "旺季")):
        weeks = 4
    if "下下周" in t or "下下星期" in t:
        offset = 2
        weeks = 1
    elif "下周" in t or "下星期" in t:
        offset = 1
        if "未来" in t or "两周" not in t and not re.search(r"\d+\s*周", t):
            weeks = 1
    return weeks, offset, f"窗口 {weeks} 周"


def _extract_categories(text: str, default: list[str] | None = None, conn: Any = None) -> list[str]:
    if any(k in text for k in ("全盘", "全部品类", "全品类", "所有品类", "所有产品", "整体", "全公司", "全部SKU", "全部sku")):
        return ["all"]
    found: list[str] = []
    # v12.6: 优先动态读取数据库主数据中的真实品类与 SKU 名称，摆脱食品行业静态词典绑定
    if conn is not None:
        try:
            db_cats = [str(r[0]) for r in conn.execute("SELECT DISTINCT category FROM skus WHERE category IS NOT NULL AND category != ''").fetchall()]
            for cat in db_cats:
                if cat in text and cat not in found:
                    found.append(cat)
            if not found:
                for row in conn.execute("SELECT sku_id, sku_name, category FROM skus").fetchall():
                    sid, sname, scat = str(row[0] or ""), str(row[1] or ""), str(row[2] or "")
                    if ((sid and sid in text) or (sname and len(sname) >= 2 and sname in text)) and scat and scat not in found:
                        found.append(scat)
        except Exception:
            pass
    for cat, kws in CATEGORY_KEYWORDS.items():
        if any(k in text for k in kws) and cat not in found:
            found.append(cat)
    return found or list(default or ["all"])


def _extract_material(text: str, conn: Any = None) -> tuple[str, str]:
    # v12.6: 优先动态匹配数据库 materials 表的真实编码与名称，兼容任意企业/任意行业主数据
    if conn is not None:
        try:
            rows = conn.execute("SELECT material_id, material_name FROM materials ORDER BY LENGTH(material_name) DESC").fetchall()
            for r in rows:
                mid, mname = str(r[0] or "").strip(), str(r[1] or "").strip()
                if mid and mid in text:
                    return mid, mname or mid
                if mname and len(mname) >= 2 and mname in text:
                    return mid, mname
        except Exception:
            pass
    for kw, mid in MATERIAL_KEYWORDS:
        if kw in text:
            return mid, kw
    return "", ""


def _extract_line(text: str, conn: Any = None) -> tuple[str, bool]:
    """v12.8: 剥离编码前缀的多粒度产线识别（支持 L2 / L2 糕点线 / 糕点线 / 糕点 / 2号线）。"""
    m = re.search(r"L\s*(\d+)", text, re.IGNORECASE)
    if m:
        return f"L{int(m.group(1))}", True
    m = re.search(r"(\d+)\s*号线", text)
    if m:
        return f"L{m.group(1)}", True
    if conn is not None:
        try:
            rows = conn.execute("SELECT line_code, line_name FROM production_lines").fetchall()
            aliases: list[tuple[str, str]] = []
            for r in rows:
                lc = str(r[0] or "").strip().upper()
                ln = str(r[1] or "").strip()
                if not lc:
                    continue
                if ln and len(ln) >= 2:
                    aliases.append((ln, lc))
                stripped = re.sub(r"^[A-Za-z]+\s*\d+\s*[-_·]?\s*", "", ln).strip()
                if stripped and len(stripped) >= 2:
                    aliases.append((stripped, lc))
                    stem = re.sub(r"(?:产线|生产线|车间|线)$", "", stripped).strip()
                    if stem and len(stem) >= 2:
                        aliases.append((stem, lc))
            aliases.sort(key=lambda x: len(x[0]), reverse=True)
            for alias, lc in aliases:
                if alias in text:
                    return lc, True
        except Exception:
            pass
    return "L4", False


def _extract_relative_date(text: str, base_d: date) -> tuple[date, str]:
    """v12.8: 完整中文相对时间解析（现在/今天/明天/后天/本周X/周X/下周X/M月D日）。"""
    mdate = re.search(r"(\d{1,2})[月/\-](\d{1,2})", text)
    if mdate:
        try:
            d = date(base_d.year, int(mdate.group(1)), int(mdate.group(2)))
            return d, "指定日期"
        except ValueError:
            pass
    if re.search(r"(现在|此刻|刚刚|马上|立刻|今天|今日|当前|突发|刚刚坏|刚坏)", text):
        return base_d, "今日(D1)"
    if re.search(r"(大后天)", text):
        return base_d + timedelta(days=3), "大后天(D4)"
    if re.search(r"(后天)", text):
        return base_d + timedelta(days=2), "后天(D3)"
    if re.search(r"(明天|明日)", text):
        return base_d + timedelta(days=1), "明天(D2)"
    wk_map = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
    mw_next = re.search(r"下(?:周|星期)([一二三四五六日天])", text)
    if mw_next:
        target_wd = wk_map[mw_next.group(1)]
        days_to_next_mon = 7 - base_d.weekday()
        return base_d + timedelta(days=days_to_next_mon + target_wd), f"下周{mw_next.group(1)}"
    mw_cur = re.search(r"(?:本周|这周|周|星期)([一二三四五六日天])", text)
    if mw_cur:
        target_wd = wk_map[mw_cur.group(1)]
        delta = (target_wd - base_d.weekday()) % 7
        return base_d + timedelta(days=delta), f"本周{mw_cur.group(1)}"
    return base_d, "默认今日(D1)"


def _extract_duration_hours(text: str) -> tuple[float, bool]:
    """v12.8: 解析停机/扰动时长，并精准识别未知修复时长(Unknown MTTR)。"""
    mh = re.search(r"(\d+(?:\.\d+)?)\s*(?:小时|h|H|个钟)", text)
    if mh:
        return max(1.0, min(72.0, float(mh.group(1)))), False
    if "半天" in text:
        return 4.0, False
    md = re.search(r"(\d+|[一二两三四五六七])\s*天", text)
    if md:
        v = _cn_to_num(md.group(1))
        if v is not None and v >= 1:
            return min(72.0, float(v) * 8.0), False
    if re.search(r"(整天|全天|一班|整班)", text):
        return 8.0, False
    return 8.0, True


def _week_axis(conn: Any) -> tuple[str, list[str], str]:
    ent = conn.execute("SELECT active_version, as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    ent_d = dict(ent) if ent is not None else {}
    ver = str(ent_d.get("active_version") or "v1.0")
    as_of = str(ent_d.get("as_of_date") or date.today().isoformat())[:10]
    rows = conn.execute(
        "SELECT DISTINCT week_start, week_end FROM forecast_baseline WHERE version = ? ORDER BY week_start",
        (ver,),
    ).fetchall()
    if not rows:
        rows = conn.execute("SELECT DISTINCT week_start, week_end FROM forecast_baseline ORDER BY week_start").fetchall()
    weeks = [str(r["week_start"])[:10] for r in rows]
    future = [w for w in weeks if w >= as_of]
    if not future:
        future = weeks[:8]
    return ver, future[:12], as_of


def _scope_base_qty(conn: Any, factory: str, categories: list[str], weeks: list[str]) -> float:
    if not weeks:
        return 0.0
    placeholders = ",".join("?" for _ in weeks)
    sql = f"""
        SELECT COALESCE(SUM(fb.baseline_qty),0) AS q, s.factory_code, s.category
        FROM forecast_baseline fb JOIN skus s ON s.sku_id = fb.sku_id
        WHERE fb.week_start IN ({placeholders})
    """
    params: list[Any] = [*weeks]
    if factory and factory != "all":
        sql += " AND s.factory_code = ?"
        params.append(factory)
    rows = conn.execute(sql + " GROUP BY s.factory_code, s.category", params).fetchall()
    total = 0.0
    for r in rows:
        cat = str(r["category"] or "")
        if "all" in categories or cat in categories:
            total += float(r["q"] or 0.0)
    return total


def _select_target_weeks(conn: Any, weeks_count: int = 2, start_offset: int = 0) -> list[str]:
    _, weeks, _ = _week_axis(conn)
    offset = max(0, min(len(weeks) - 1, int(start_offset or 0))) if weeks else 0
    cnt = max(1, min(8, len(weeks) - offset or 1, int(weeks_count or 2)))
    return weeks[offset : offset + cnt]


def _format_cats(cats: list[str]) -> str:
    if not cats or "all" in cats:
        return "全品类"
    return "/".join(cats)


def describe_params(conn: Any, params: dict[str, Any]) -> dict[str, Any]:
    """根据规范化参数生成业务可读标签与摘要。"""
    ft = str(params.get("factor_type") or "demand")
    cats = [str(c) for c in (params.get("categories") or ["all"])]
    weeks_count = int(params.get("weeks_count") or 2)
    start_offset = int(params.get("start_offset") or 0)
    warnings: list[str] = []
    if ft == "capacity":
        line = str(params.get("line_code") or "L4")
        hours = float(params.get("hours") or 8.0)
        start_date = str(params.get("start_date") or "")
        unk = bool(params.get("unknown_duration"))
        dtype = str(params.get("down_type") or "突发故障")
        sp_pct = int(params.get("degraded_speed_pct") or 100)
        if sp_pct < 100:
            label = f"降速/限产：{line} 负荷降至 {sp_pct}% ({hours:g}h)"
            summary = f"降速限产 · {line} · 效率 {sp_pct}% · {start_date}"
            basis = f"规则解析：识别到设备降速/限产信号，按 {line} 效率 {sp_pct}%（持续 {hours:g}h）重排"
        elif unk:
            label = f"突发停机：{line} 故障（修复时长待定，暂按 {hours:g}h 推演）"
            summary = f"突发故障 · {line} · 暂按 {hours:g}h（支持切换 4h/8h/24h 三档）· {start_date}"
            basis = f"规则解析：识别到 {line} 突发故障且修复时间未知，默认按停班 1 天（{hours:g}h）穿透冻结区重排，可一键切换短修/停班/多日三档"
        else:
            label = f"{dtype}：{line} 停机 {hours:g}h"
            summary = f"产能影响 · {line} · {hours:g} 小时" + (f" · {start_date}" if start_date else "")
            basis = f"规则解析：识别到 {line} {dtype}，按 {start_date} 停机 {hours:g} 小时穿透冻结区重排"
        if not params.get("_line_detected", True):
            warnings.append("未识别具体产线，默认按 L4 评估，可在编辑中调整产线与时长")
        return {"factor_type": "capacity", "factor_label": label, "summary": summary, "interpretation_basis": basis, "warnings": warnings, "actionable": True}
    if ft in ("utility_outage", "warehouse_env_limit"):
        hours = float(params.get("hours") or 4.0)
        start_date = str(params.get("start_date") or "")
        sp_pct = int(params.get("degraded_speed_pct") or (100 if ft == "utility_outage" else 75))
        lines_aff = list(params.get("affected_lines") or [])
        scope_lbl = f"全厂 {len(lines_aff)} 条产线" if lines_aff else "全厂产线"
        if ft == "utility_outage":
            label = f"公用工程/限电群停：{scope_lbl} 停 {hours:g}h"
            summary = f"群停扰动 · {scope_lbl} · {hours:g}h · {start_date}"
            basis = f"规则解析：识别到全厂限电/公用工程故障，对 {scope_lbl} 同步写入 {hours:g}h 停机窗口并全厂重排"
        else:
            label = f"爆仓/环保限产：{scope_lbl} 降负荷至 {sp_pct}%"
            summary = f"限产扰动 · {scope_lbl} · 产能 {sp_pct}% · {start_date}"
            basis = f"规则解析：识别到爆仓/环保限产信号，对 {scope_lbl} 统一下调日可用产能至 {sp_pct}% 并重排"
        return {"factor_type": ft, "factor_label": label, "summary": summary, "interpretation_basis": basis, "warnings": warnings, "actionable": True}
    if ft == "supply":
        mid = str(params.get("material_id") or "M-003")
        mrow = conn.execute("SELECT material_name FROM materials WHERE material_id = ?", (mid,)).fetchone() if _table_exists(conn, "materials") else None
        mname = str(params.get("material_name") or (dict(mrow).get("material_name") if mrow is not None else mid))
        delay = int(params.get("delay_days") or 2)
        label = f"原料延迟：{mname} 到货推迟 {delay} 天"
        summary = f"供应影响 · {mname}（{mid}）· 延迟 {delay} 天"
        basis = f"规则解析：识别到物料到货延迟，按 {mname} 推迟 {delay} 天建模"
        return {"factor_type": "supply", "factor_label": label, "summary": summary, "interpretation_basis": basis, "warnings": warnings, "actionable": True}
    if ft == "cost":
        shock = float(params.get("cost_shock_pct") or 0.0)
        label = f"成本冲击：原料成本 {shock:+.1f}%"
        summary = f"成本影响 · {_format_cats(cats)} · {shock:+.1f}% · {weeks_count} 周"
        basis = f"规则解析：识别到原料/物流涨价信号，按成本 {shock:+.1f}% 冲击毛利率（原料成本占 COGS 约 60%）"
        if abs(shock) < 0.05:
            warnings.append("成本冲击幅度为 0，不产生量化操作；请编辑幅度")
        return {"factor_type": "cost", "factor_label": label, "summary": summary, "interpretation_basis": basis, "warnings": warnings, "actionable": abs(shock) >= 0.05}
    if ft in ("demand", "weather", "promo"):
        pct = float(params.get("pct") or 0.0)
        prefix = "天气冲击" if ft == "weather" else ("促销拉动" if ft == "promo" else "需求变化")
        label = f"{prefix}：{_format_cats(cats)} {pct:+.1f}%"
        summary = f"{_format_cats(cats)} · {weeks_count} 周 · {pct:+.1f}%"
        basis = f"规则解析：识别到{('天气' if ft == 'weather' else '需求')}信号，影响范围 {_format_cats(cats)}，幅度 {pct:+.1f}%，窗口 {weeks_count} 周"
        if abs(pct) < 0.05:
            warnings.append("影响幅度为 0，不产生量化操作；可在编辑中设置幅度或关闭该条")
        return {"factor_type": ft, "factor_label": label, "summary": summary, "interpretation_basis": basis, "warnings": warnings, "actionable": abs(pct) >= 0.05}
    return {
        "factor_type": "unrecognized",
        "factor_label": "未识别为可量化因子",
        "summary": "暂未识别为可量化的需求/产能/原料/成本事件",
        "interpretation_basis": "规则解析未命中；请编辑为可量化因子（需求% / 停机小时 / 原料延迟天数 / 成本%）或改用示例模板",
        "warnings": ["该条暂不可推演，可编辑参数或删除"],
        "actionable": False,
    }


def _table_exists(conn: Any, table: str) -> bool:
    try:
        row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (table,)).fetchone()
        return row is not None
    except Exception:
        return True


def normalize_params(conn: Any, params: dict[str, Any], *, default_factor: str = "demand") -> dict[str, Any]:
    """清洗并约束参数（幅度、品类、周数、物料/产线等）。"""
    p = dict(params or {})
    ft = str(p.get("factor_type") or default_factor).lower()
    if ft in ("weather", "promo", "demand"):
        ft = ft
    elif ft in ("capacity", "supply", "cost", "utility_outage", "warehouse_env_limit"):
        ft = ft
    else:
        ft = "demand" if str(p.get("pct") or 0) else "unrecognized"
    p["factor_type"] = ft
    raw_cats = p.get("categories")
    if raw_cats is None:
        raw_cats = [p.get("scope_value")] if p.get("scope_value") else ["all"]
    if isinstance(raw_cats, str):
        raw_cats = [raw_cats]
    cats: list[str] = []
    for c in raw_cats:
        s = str(c).strip()
        if not s:
            continue
        if s in ("全部", "全盘", "全品类", "所有", "ALL", "all"):
            cats = ["all"]
            break
        if s not in cats:
            cats.append(s)
    p["categories"] = cats or ["all"]
    if p.get("sku_ids"):
        p["scope_type"] = "sku"
    elif categories_are_all(p["categories"]):
        p["scope_type"] = "all"
    else:
        p["scope_type"] = "category"
    p["weeks_count"] = int(max(1, min(8, int(p.get("weeks_count") or 2))))
    p["start_offset"] = int(max(0, min(4, int(p.get("start_offset") or 0))))
    if ft in ("demand", "weather", "promo"):
        p["pct"] = round(max(-50.0, min(100.0, float(p.get("pct") or 0.0))), 2)
    elif ft == "cost":
        p["cost_shock_pct"] = round(max(-30.0, min(50.0, float(p.get("cost_shock_pct") or 0.0))), 2)
    elif ft == "capacity":
        p["line_code"] = str(p.get("line_code") or "L4").upper()
        p["hours"] = round(max(1.0, min(24.0, float(p.get("hours") or 4.0))), 1)
    elif ft == "supply":
        p["material_id"] = str(p.get("material_id") or "M-003").upper()
        p["delay_days"] = int(max(1, min(14, int(p.get("delay_days") or 2))))
    return p


def categories_are_all(cats: list[str]) -> bool:
    return not cats or any(str(c).strip().lower() in ("all", "全部", "全盘", "全品类") for c in cats)



def split_compound_clauses(text: str) -> list[str]:
    """检测多子句复合口语（如「礼盒砍掉20%，但饮料多卖15%」），返回拆解后的业务子句列表。"""
    raw = re.sub(r"\s+", " ", (text or "").strip())
    if not raw:
        return []
    parts = [p.strip(" ，,。；;") for p in re.split(r"(?:同时|另外|但是|但|不过|而且|且|；|;|[，,](?=[^，,]{2,}(?:反而|却)))", raw) if p.strip(" ，,。；;")]
    return [p for p in parts if len(p) >= 4]


def _try_llm_parse_event(conn: Any, text: str) -> dict[str, Any] | None:
    """复杂/未识别口语的轻量 LLM 语义解析兜底；无 Key 时零延迟返回 None。"""
    if conn is None:
        return None
    try:
        from backend.app.agent.llm_client import chat_json, get_effective_llm_config

        cfg = get_effective_llm_config(conn)
        if not cfg.enabled or not cfg.api_key:
            return None
        sys_p = (
            "你是食品制造厂产销计划事件解析器。把厂长/计划员的一句口语事件解析成严格 JSON："
            '{"factor_type": "demand|supply|capacity|cost|promo", '
            '"categories": ["礼盒"|"糖果"|"糕点"|"零食"|"冲调"|"饮料"|"all"], '
            '"pct": 15.0, "weeks_count": 4, "delay_days": 0, "cost_shock_pct": 0.0, '
            '"basis": "一句话解析依据", "confidence": 0.82}。'
            '若无法判断返回 {"factor_type": "unrecognized"}。'
        )
        res = chat_json(sys_p, f"事件描述：{text}", conn=conn, max_tokens=220, temperature=0.1)
        if not isinstance(res, dict) or res.get("factor_type") not in ("demand", "supply", "capacity", "cost", "promo"):
            return None
        ft = str(res["factor_type"])
        raw_params: dict[str, Any] = {
            "factor_type": ft,
            "categories": res.get("categories") or ["all"],
            "weeks_count": int(res.get("weeks_count") or 4),
        }
        if ft in ("demand", "promo"):
            raw_params["pct"] = float(res.get("pct") or 10.0)
        elif ft == "supply":
            raw_params["delay_days"] = int(res.get("delay_days") or 3)
            raw_params["cost_shock_pct"] = float(res.get("cost_shock_pct") or 0.0)
        elif ft == "cost":
            raw_params["cost_shock_pct"] = float(res.get("cost_shock_pct") or 5.0)
        params = normalize_params(conn, raw_params, default_factor=ft)
        parsed = describe_params(conn, params)
        parsed["interpretation_basis"] = f"语义模型解析：{res.get('basis') or parsed.get('interpretation_basis', '')}"
        parsed["params"] = params
        parsed["confidence"] = round(max(0.55, min(0.95, float(res.get("confidence") or 0.8))), 2)
        parsed["parse_mode"] = "llm_semantic"
        parsed["needs_manual_confirm"] = parsed["confidence"] < 0.78
        return parsed
    except Exception:
        return None


def parse_manual_input(conn: Any, text: str, *, factory: str = "all") -> dict[str, Any]:
    """将用户手输的一段自然语言解析为结构化影响标签（规则透明，不调用外部 LLM）。"""
    raw = str(text or "").strip()
    if not raw:
        return {
            "factor_type": "unrecognized",
            "factor_label": "空输入",
            "summary": "请输入一条消息或想法",
            "params": {"factor_type": "unrecognized"},
            "interpretation_basis": "输入为空",
            "confidence": 0.0,
            "warnings": ["请输入事件描述，例如：经销商反馈年货礼盒订单多 30%"],
            "actionable": False,
        }
    t = raw.replace(" ", "")
    weeks_count, start_offset, _ = _extract_weeks_count(raw)
    pct = _extract_pct(raw)
    warnings: list[str] = []

    _, _, _as_of_s = _week_axis(conn)
    try:
        _base_d = datetime.strptime(_as_of_s, "%Y-%m-%d").date()
    except ValueError:
        _base_d = date.today()

    # 1A) 公用工程/限电群停
    if re.search(r"(全厂限电|限电|停电|空压机|锅炉|冷机|公用工程|全厂停产)", t):
        hours, is_unk = _extract_duration_hours(raw)
        start_d, _ = _extract_relative_date(raw, _base_d)
        all_lines = [str(r[0]) for r in conn.execute("SELECT line_code FROM production_lines ORDER BY line_code").fetchall()] if conn is not None else ["L1", "L2", "L3", "L4"]
        params = normalize_params(conn, {
            "factor_type": "utility_outage", "hours": hours, "unknown_duration": is_unk,
            "start_date": start_d.isoformat(), "affected_lines": all_lines, "degraded_speed_pct": 100,
        })
        parsed = describe_params(conn, params)
        parsed.update({"params": params, "confidence": 0.90})
        return parsed

    # 1B) 爆仓限产 / 环保督察错峰降负荷
    if re.search(r"(爆仓|库容满|环保限产|环保督察|错峰|限产)", t):
        hours, _ = _extract_duration_hours(raw)
        start_d, _ = _extract_relative_date(raw, _base_d)
        drop_pct = abs(pct) if pct is not None else 25.0
        sp_pct = int(max(20, min(95, round(100.0 - drop_pct))))
        all_lines = [str(r[0]) for r in conn.execute("SELECT line_code FROM production_lines ORDER BY line_code").fetchall()] if conn is not None else ["L1", "L2", "L3", "L4"]
        params = normalize_params(conn, {
            "factor_type": "warehouse_env_limit", "hours": max(8.0, hours),
            "start_date": start_d.isoformat(), "affected_lines": all_lines, "degraded_speed_pct": sp_pct,
        })
        parsed = describe_params(conn, params)
        parsed.update({"params": params, "confidence": 0.88})
        return parsed

    # 1C) 设备带病降速运行（Derating）
    if re.search(r"(降速|降效|效率降|效率下降|产能降|带病运行|速度降)", t):
        line, line_detected = _extract_line(raw, conn=conn)
        hours, _ = _extract_duration_hours(raw)
        start_d, _ = _extract_relative_date(raw, _base_d)
        m_to = re.search(r"(?:降到|降至|保持在)\s*(\d{2})\s*%", raw)
        if m_to:
            sp_pct = int(max(20, min(95, int(m_to.group(1)))))
        else:
            drop_pct = abs(pct) if pct is not None else 30.0
            sp_pct = int(max(20, min(95, round(100.0 - drop_pct))))
        params = normalize_params(conn, {
            "factor_type": "capacity", "line_code": line, "hours": max(8.0, hours),
            "start_date": start_d.isoformat(), "weeks_count": 1, "_line_detected": line_detected,
            "down_type": "带病降速", "degraded_speed_pct": sp_pct, "unknown_duration": False,
        })
        parsed = describe_params(conn, params)
        parsed.update({"params": params, "confidence": 0.90 if line_detected else 0.72})
        return parsed

    # 1D) 班组缺勤/减班 或 质检返工占线
    if re.search(r"(缺人|请假|缺勤|减班|单班|招不到人|返工|重包装|抽检异常|复检)", t):
        line, line_detected = _extract_line(raw, conn=conn)
        hours, is_unk = _extract_duration_hours(raw)
        start_d, _ = _extract_relative_date(raw, _base_d)
        is_rework = bool(re.search(r"(返工|重包装|抽检异常|复检)", t))
        dtype = "质检返工占线" if is_rework else "班组减班"
        params = normalize_params(conn, {
            "factor_type": "capacity", "line_code": line, "hours": hours if not is_unk else 4.0,
            "start_date": start_d.isoformat(), "weeks_count": 1, "_line_detected": line_detected,
            "down_type": dtype, "degraded_speed_pct": 100, "unknown_duration": False,
        })
        parsed = describe_params(conn, params)
        parsed.update({"params": params, "confidence": 0.88 if line_detected else 0.70})
        return parsed

    # 1E) 突发产能停机 / 模具工装故障 / 未知 MTTR
    if re.search(r"(停机|检修|故障|维修|停产|设备坏|机器坏|坏了|抢修|宕机|停线|模具坏|工装坏)", t) and not re.search(r"(涨价|成本|延迟|到货)", t):
        line, line_detected = _extract_line(raw, conn=conn)
        hours, is_unk = _extract_duration_hours(raw)
        start_d, _ = _extract_relative_date(raw, _base_d)
        dtype = "模具/工装故障" if re.search(r"(模具|工装)", t) else "突发故障"
        params = normalize_params(conn, {
            "factor_type": "capacity", "line_code": line, "hours": hours,
            "start_date": start_d.isoformat(), "weeks_count": 1, "_line_detected": line_detected,
            "down_type": dtype, "degraded_speed_pct": 100, "unknown_duration": is_unk,
            "mttr_tiers": [
                {"label": "短修 (4h)", "hours": 4},
                {"label": "停班 1 天 (8h)", "hours": 8},
                {"label": "停线 3 天 (24h)", "hours": 24},
            ] if is_unk else [],
        })
        parsed = describe_params(conn, params)
        parsed.update({"params": params, "confidence": 0.92 if line_detected else 0.68})
        return parsed

    # 2) 原料延迟
    if re.search(r"(延迟|到货晚|推迟|断供|缺料|缺货|供应商|没到货|晚到|迟到|抽检不合格|退货|来料异常|IQC)", t) and not re.search(r"(涨价|提价|成本压力|降价)", t):
        mid, kw = _extract_material(raw, conn=conn)
        if not mid:
            mid = "M-003"
            warnings.append("未识别具体物料，默认按凤梨馅(M-003)评估，可编辑物料")
        md = re.search(r"(\d+|[一二两三四五六七八九十])\s*天", raw)
        days = 2
        if md:
            v = _cn_to_num(md.group(1))
            if v is not None:
                days = int(max(1, min(14, v)))
        params = normalize_params(conn, {
            "factor_type": "supply", "material_id": mid, "delay_days": days,
            "categories": _extract_categories(raw, ["all"]), "weeks_count": 1,
        })
        parsed = describe_params(conn, params)
        parsed["warnings"].extend(warnings)
        parsed.update({"params": params, "confidence": 0.84 if kw else 0.66})
        return parsed

    # 3) 成本冲击（原料/运费/包材涨价）
    if re.search(
        r"(涨价|提价|成本上升|成本上涨|成本压力|成本增加|成本走高|原料成本|原材料成本|原料价格|原材料价格|采购价|采购价格|采购成本|进价|原料价|糖价|油价|运费涨|运费上涨|包装涨|包材涨|人工涨|加价|"
        r"(?:白砂糖|棕榈油|面粉|奶粉|黄油|油脂|包材|纸箱|铝材|钢材|糖).{0,8}(?:涨|贵|上升|走高))",
        t,
    ):
        pct_v = pct if pct is not None else 5.0
        if any(k in t for k in ("降价", "回落", "下跌", "走弱", "下调")):
            pct_v = -abs(pct_v)
        else:
            pct_v = abs(pct_v)
        default_cats = ["糖果", "糕点", "零食"]
        if any(k in t for k in ("白砂糖", "糖价", "糖浆", "食糖")):
            default_cats = ["糖果", "糕点", "饮料"]
        elif any(k in t for k in ("包材", "包装", "瓶坯", "纸箱")):
            default_cats = ["饮料", "礼盒", "零食"]
        elif any(k in t for k in ("运费", "物流", "冷链")):
            default_cats = ["礼盒", "糕点", "饮料"]
        cats = _extract_categories(raw, default_cats)
        if cats == ["all"] and not any(k in t for k in ("全盘", "全品类", "全部")):
            cats = default_cats
        params = normalize_params(conn, {
            "factor_type": "cost", "cost_shock_pct": round(pct_v, 1), "categories": cats, "weeks_count": 4,
        })
        parsed = describe_params(conn, params)
        parsed["warnings"].append("成本冲击按原料成本占 COGS 约 60% 折算毛利率变化，属于情景估算，可在编辑中调整比例与品类")
        parsed.update({"params": params, "confidence": 0.82})
        return parsed

    # 4) 需求 / 天气 / 促销类
    demand_kw = re.search(
        r"(订单|急单|加单|补货|经销商|客户|渠道|大促|促销|活动|直播|年货|春节|中秋|国庆|需求|销量|卖不动|滞销|砍单|退货|下滑|减少|增加|增长|上涨|涨|跌|飙升|多|少|超出|超预期|断货|竞品|降价|天气|气温|降温|寒潮|高温|下雨|暴雨|大雨|台风|冷空气|下雪|热浪|酷暑|消费者|门店|商超|团购|礼盒|旺|爆单|回暖|疲软|遇冷|难卖|抢购|缺货|到店|客流)",
        t,
    )
    if demand_kw:
        is_weather = bool(re.search(r"(天气|降温|寒潮|高温|下雨|暴雨|大雨|台风|冷空气|下雪|热浪|酷暑|气温)", t))
        is_promo = bool(re.search(r"(大促|促销|活动|直播|满减|年货节|双11|双十二|618|折扣)", t))
        competitor_threat = bool(re.search(r"(竞品|竞争对手|对手)", t)) and bool(
            re.search(r"(抢|分流|流失|大促|促销|活动|降价|冲击|挤压)", t)
        )
        if competitor_threat:
            # 竞品促销/抢单属于需求风险，不是本企业促销拉动
            ft = "demand"
            cats = _extract_categories(raw, ["all"])
        elif is_weather:
            ft = "weather"
            default_cats = ["饮料"]
            if any(k in t for k in ("下雨", "暴雨", "大雨", "台风", "下雪")):
                default_cats = ["礼盒", "糕点", "糖果", "零食"]
            elif any(k in t for k in ("高温", "热浪", "酷暑")):
                default_cats = ["饮料", "冲调"]
            cats = _extract_categories(raw, default_cats)
            if pct is None:
                if any(k in t for k in ("高温", "热浪", "酷暑")):
                    pct = 8.0
                elif any(k in t for k in ("降温", "寒潮", "冷空气", "低温")):
                    pct = -8.0
                elif any(k in t for k in ("下雨", "暴雨", "大雨", "台风", "下雪")):
                    pct = -3.0
                else:
                    pct = -5.0
        elif is_promo:
            ft = "promo"
            cats = _extract_categories(raw, ["all"])
        else:
            ft = "demand"
            cats = _extract_categories(raw, ["all"])

        # 箱数折算：仅当用户没有写百分比时，用目标范围预测基准折算为百分比
        if pct is None and ft != "weather":
            mg = re.search(r"(\d+(?:\.\d+)?)\s*箱", raw)
            if mg:
                qty = float(mg.group(1))
                weeks_sel = _select_target_weeks(conn, weeks_count, start_offset)
                base = _scope_base_qty(conn, factory, cats, weeks_sel)
                if base > 0:
                    derived = round(min(100.0, max(-50.0, qty / base * 100.0)), 1)
                    pct = derived
                    warnings.append(f"按 {qty:g} 箱折算约为目标范围需求的 {derived:.1f}%（基准 {base:,.0f} 箱）")

        neg = bool(
            re.search(r"(卖不动|滞销|下滑|减少|砍单|退货|遇冷|疲软|不行|难卖|取消|少|跌|降|淡季|下降|萎缩|抢走|流失|分流|挤压|走弱|冲击)", t)
        ) and not bool(re.search(r"(不少|不错|不缺|减少库存)", t))
        if "降温" in t and not re.search(r"(跌|下降|下滑|减少|卖不动|滞销|砍单|遇冷|疲软|难卖|少)", t):
            neg = False
        pos = bool(
            re.search(r"(急单|加单|补货|增加|增长|上涨|涨|多出|超出|超预期|大促|促销|活动|旺|热销|爆单|抢购|回暖|提升|加量|翻倍|上升|增多|向好|紧张)", t)
        )
        if competitor_threat:
            neg = True
        if pct is not None:
            if pct < 0 or competitor_threat:
                pct = -abs(float(pct))
            elif neg and not re.search(r"(增长|上涨|增加|多|提升|回暖|超预期)", t):
                pct = -abs(float(pct))
            elif any(k in t for k in ("卖不动", "滞销", "砍单", "退货", "下滑", "下降", "减少", "遇冷", "疲软", "难卖", "抢走", "流失", "萎缩", "跌")):
                pct = -abs(float(pct))
            else:
                pct = abs(float(pct))
        else:
            if ft == "promo":
                pct = 15.0
            elif neg and not pos:
                pct = -10.0
            elif pos:
                pct = 15.0 if re.search(r"(急单|加单|大促|爆单|抢购)", t) else 10.0
            else:
                pct = 10.0
        # 若写下“卖不动/砍单”等明确负向词，强制为负
        if any(k in t for k in ("卖不动", "滞销", "砍单", "退货", "下滑", "下降", "遇冷", "疲软", "难卖", "抢走", "流失", "萎缩")) and "缺口" not in t:
            pct = -abs(float(pct))
        params = normalize_params(conn, {
            "factor_type": ft, "pct": round(float(pct), 1), "categories": cats,
            "weeks_count": weeks_count, "start_offset": start_offset,
        })
        parsed = describe_params(conn, params)
        parsed["warnings"].extend(warnings)
        if any(k in t for k in ("年货", "春节", "大促", "礼盒")) and start_offset == 0:
            parsed["interpretation_basis"] += "；结合节令/大促默认覆盖 4 周窗口"
        if not cats or cats == ["all"]:
            parsed["interpretation_basis"] += "；未识别具体品类，默认按全品类评估，可编辑为指定品类"
        clauses = split_compound_clauses(t)
        conf_val = 0.86 if pct is not None else 0.72
        if len(clauses) >= 2:
            llm_try = _try_llm_parse_event(conn, t)
            if llm_try is not None:
                llm_try["compound_clauses"] = clauses
                return llm_try
            parsed["warnings"].append(f"检测到复合口语（含 {len(clauses)} 段子句），建议拆成多条独立事件分别加入篮子以获得精准归因")
            conf_val = min(conf_val, 0.68)
        parsed.update({
            "params": params,
            "confidence": conf_val,
            "parse_mode": "local_rule",
            "needs_manual_confirm": conf_val < 0.75,
            "compound_clauses": clauses if len(clauses) >= 2 else [],
        })
        return parsed

    # 5) 未识别 -> 尝试轻量 LLM 语义兜底，无 Key 时标记需人工确认
    llm_parsed = _try_llm_parse_event(conn, t)
    if llm_parsed is not None:
        return llm_parsed
    params = {"factor_type": "unrecognized"}
    parsed = describe_params(conn, params)
    parsed.update({
        "params": params,
        "confidence": 0.2,
        "parse_mode": "local_rule_fallback",
        "needs_manual_confirm": True,
    })
    return parsed


def _sync_point_pct(text: str, pct: float) -> str:
    """把预设文案中的点估计百分比同步为参数幅度，避免旧缓存出现「标签 -4.0% / 参数 -3.4%」口径不一致。"""
    if not text:
        return text
    return re.sub(r"[+-]?\d+(?:\.\d+)?%", f"{pct:+.1f}%", text, count=1)


def parsed_from_preset(conn: Any, preset: dict[str, Any], *, raw_input: str = "") -> dict[str, Any]:
    """将由情报/天气/单事件生成的结构化预设转为标准 parsed 结构。"""
    p = dict(preset or {})
    params = normalize_params(conn, dict(p.get("params") or {}), default_factor=str(p.get("factor_type") or "demand"))
    if p.get("factor_type") in ("demand", "weather", "promo"):
        params["factor_type"] = str(p.get("factor_type"))
    desc = describe_params(conn, params)
    warnings = list(dict.fromkeys([*(p.get("warnings") or []), *desc.get("warnings", [])]))
    label = str(p.get("factor_label") or desc["factor_label"])
    summary = str(p.get("summary") or desc["summary"])
    if params.get("factor_type") in ("demand", "weather", "promo"):
        point_pct = float(params.get("pct") or 0.0)
        label = _sync_point_pct(label, point_pct)
        summary = _sync_point_pct(summary, point_pct)
    return {
        "factor_type": params.get("factor_type", desc["factor_type"]),
        "factor_label": label,
        "summary": summary,
        "params": params,
        "interpretation_basis": str(p.get("interpretation_basis") or desc["interpretation_basis"]),
        "confidence": float(p.get("confidence") if p.get("confidence") is not None else 0.78),
        "warnings": warnings,
        "actionable": bool(p.get("actionable", desc["actionable"])),
    }


def item_from_event_params(conn: Any, event_text: str, event_params: dict[str, Any]) -> dict[str, Any]:
    """旧版 /sandbox/event 单事件入口兼容：转换为事件篮子首项，保留原文与解析标签。"""
    ep = dict(event_params or {})
    et = str(ep.get("event_type") or "market").lower()
    p: dict[str, Any] = {}
    warnings: list[str] = []
    if et in ("insert", "urgent"):
        sku_id = str(ep.get("sku_id") or "").upper()
        qty = float(ep.get("qty") or 0.0)
        weeks_sel = _select_target_weeks(conn, 2, 0)
        pct = float(ep.get("pct") or 0.0)
        if not pct and qty > 0 and sku_id:
            row = conn.execute(
                f"SELECT COALESCE(SUM(baseline_qty),0) q FROM forecast_baseline WHERE version = (SELECT active_version FROM enterprise_config WHERE id=1) AND sku_id = ? AND week_start IN ({','.join('?' for _ in weeks_sel)})",
                (sku_id, *weeks_sel),
            ).fetchone()
            base = float(row["q"] or 0.0) if row else 0.0
            pct = round(min(100.0, max(-50.0, qty / base * 100.0)), 1) if base > 0 else 15.0
        p = {"factor_type": "demand", "pct": pct or 15.0, "categories": ["all"], "weeks_count": 2}
        if sku_id:
            p["sku_ids"] = [sku_id]
            p["scope_type"] = "sku"
        warnings.append("由单事件入口自动折算为需求百分比（原事件包含具体 SKU 急单/插单）")
    elif et in ("downtime",):
        p = {"factor_type": "capacity", "line_code": str(ep.get("line_code") or "L4").upper(), "hours": float(ep.get("hours") or 4.0), "start_date": str(ep.get("start_date") or "")}
    elif et in ("material", "material_delay"):
        p = {"factor_type": "supply", "material_id": str(ep.get("material_code") or ep.get("material_id") or "M-003").upper(), "delay_days": int(ep.get("delay_days") or 2), "weeks_count": 1}
    elif et in ("promo", "market"):
        p = {"factor_type": "demand", "pct": float(ep.get("pct") or 20.0), "categories": ["all"], "weeks_count": 2}
    elif et in ("clearance",):
        p = {"factor_type": "demand", "pct": -min(30.0, float(ep.get("discount_pct") or 15.0)), "categories": ["all"], "weeks_count": 2}
    else:
        p = {"factor_type": "demand", "pct": float(ep.get("pct") or 10.0), "categories": ["all"], "weeks_count": 2}
    params = normalize_params(conn, p)
    desc = describe_params(conn, params)
    return {
        "raw_input": str(event_text or "单事件推演输入"),
        "source_type": "manual",
        "source_label": "手输事件",
        "source_ref": {"origin": "legacy_event", "event_type": et},
        "parsed": {
            **desc,
            "params": params,
            "confidence": 0.8,
            "warnings": list(dict.fromkeys([*desc.get("warnings", []), *warnings])),
        },
    }


def create_item(
    conn: Any,
    *,
    item_id: str,
    raw_input: str = "",
    source_type: str = "manual",
    source_ref: dict[str, Any] | None = None,
    preset: dict[str, Any] | None = None,
    intel_id: str = "",
    weather_spec: dict[str, Any] | None = None,
    factory: str = "all",
    enabled: bool = True,
) -> dict[str, Any]:
    """创建一条事件篮子项（不写正式库）。"""
    st = str(source_type or "manual").lower()
    ref = dict(source_ref or {})
    raw = str(raw_input or "").strip()
    if st == "intel":
        intel_item = industry_intel.get_item(conn, intel_id) if intel_id else None
        if intel_item is None:
            # 允许直接传 preset + source_ref（情报已在外部构造）
            if not preset:
                raise ValueError(f"未找到行业情报：{intel_id}")
            if not raw:
                raw = str(ref.get("title") or "行业情报")
        else:
            raw = intel_item["title"]
            preset = intel_item.get("sandbox_preset") or preset
            ref = {
                "intel_id": intel_item["item_id"],
                "title": intel_item["title"],
                "summary": intel_item["summary"],
                "source_name": intel_item["source_name"],
                "source_url": intel_item["source_url"],
                "published_at": intel_item["published_at"],
                "category": intel_item["category"],
                "risk_level": intel_item["risk_level"],
                "risk_label": intel_item["risk_label"],
                "quant_impact": intel_item.get("quant_impact") or {},
            }
        source_label = "行业情报"
        if preset:
            parsed = parsed_from_preset(conn, preset, raw_input=raw)
        else:
            parsed = parse_manual_input(conn, raw, factory=factory)
            parsed["warnings"].append("该情报未携带结构化预设，已按原文规则解析，请核对后使用")
    elif st == "weather":
        spec = dict(weather_spec or {})
        location = str(spec.get("location") or ref.get("location") or "东莞市")
        start_date = str(spec.get("start_date") or ref.get("start_date") or date.today().isoformat())
        end_date = str(spec.get("end_date") or spec.get("start_date") or ref.get("end_date") or start_date)
        built = weather.weather_preset_for_sandbox(conn, location=location, start_date=start_date, end_date=end_date)
        raw = str(built["raw_input"])
        ref = dict(built.get("source_ref") or {})
        parsed = parsed_from_preset(conn, built["preset"], raw_input=raw)
        source_label = "天气信号"
    else:
        st = "manual"
        source_label = "手输消息"
        if preset:
            parsed = parsed_from_preset(conn, preset, raw_input=raw)
        else:
            parsed = parse_manual_input(conn, raw, factory=factory)
    if not parsed.get("params"):
        parsed["params"] = {"factor_type": "unrecognized"}
    return {
        "id": item_id,
        "source_type": st,
        "source_label": source_label,
        "raw_input": raw or "（无原文）",
        "source_ref": ref,
        "enabled": bool(enabled),
        "parsed": parsed,
        "created_at": weather._fmt_dt(),
    }


def update_item(conn: Any, item: dict[str, Any], *, raw_input: str | None = None, enabled: bool | None = None, params_patch: dict[str, Any] | None = None, factory: str = "all") -> dict[str, Any]:
    """编辑篮子条目：支持改原文重解析、改参数、启停。"""
    out = {**item, "parsed": {**dict(item.get("parsed") or {}), "params": dict((item.get("parsed") or {}).get("params") or {})}}
    if enabled is not None:
        out["enabled"] = bool(enabled)
    if raw_input is not None and str(raw_input).strip() and str(raw_input).strip() != str(item.get("raw_input") or "").strip():
        out["raw_input"] = str(raw_input).strip()
        if out.get("source_type") == "manual":
            reparsed = parse_manual_input(conn, out["raw_input"], factory=factory)
        else:
            # 外部信号的原文不可改义，按参数编辑处理；保留原解析标签
            reparsed = dict(out["parsed"])
        out["parsed"] = {**reparsed, "params": dict(reparsed.get("params") or {})}
    if params_patch:
        old_params = dict((out.get("parsed") or {}).get("params") or {})
        merged = {**old_params, **params_patch}
        if "factor_type" in params_patch and "pct" not in params_patch and params_patch["factor_type"] in ("demand", "weather", "promo"):
            merged.setdefault("pct", old_params.get("pct", 5.0))
        if "categories" in params_patch and isinstance(params_patch["categories"], str):
            merged["categories"] = [params_patch["categories"]]
        params = normalize_params(conn, merged, default_factor=str(merged.get("factor_type") or "demand"))
        if merged.get("_line_detected") is None and "line_code" in params_patch:
            merged["_line_detected"] = True
        desc = describe_params(conn, {**params, **({"categories": params.get("categories")} if params else {})})
        old_parsed = dict(out.get("parsed") or {})
        old_parsed["params"] = params
        old_parsed["factor_type"] = params.get("factor_type", desc["factor_type"])
        old_parsed["factor_label"] = desc["factor_label"]
        old_parsed["summary"] = desc["summary"]
        old_parsed["actionable"] = desc["actionable"]
        old_parsed["interpretation_basis"] = f"人工编辑参数：{desc['interpretation_basis']}"
        old_parsed["confidence"] = max(0.7, float(old_parsed.get("confidence") or 0.7))
        old_parsed["warnings"] = list(dict.fromkeys([*params_patch.get("_warnings", []), *desc.get("warnings", [])])) if isinstance(params_patch.get("_warnings"), list) else desc.get("warnings", [])
        out["parsed"] = old_parsed
    return out


def item_ops(conn: Any, item: dict[str, Any], *, factory: str, note_prefix: str = "") -> list[dict[str, Any]]:
    """将一条启用的事件篮子项转为真实沙箱操作描述（不含 aps 同步/重排，由引擎统一追加）。"""
    parsed = item.get("parsed") or {}
    params = dict(parsed.get("params") or {})
    if not parsed.get("actionable", True):
        return []
    ft = str(params.get("factor_type") or parsed.get("factor_type") or "demand")
    cats = [str(c) for c in (params.get("categories") or ["all"])]
    weeks = _select_target_weeks(conn, int(params.get("weeks_count") or 2), int(params.get("start_offset") or 0))
    raw_txt = str(item.get("raw_input") or "")
    short_raw = (raw_txt[:44] + "…") if len(raw_txt) > 44 else raw_txt
    note = f"{note_prefix}多因子篮子[{item.get('id')}] {parsed.get('factor_label')}｜{short_raw}"
    ops: list[dict[str, Any]] = []
    item_id = str(item.get("id") or "")

    if ft in ("demand", "weather", "promo"):
        pct = float(params.get("pct") or 0.0)
        if abs(pct) < 0.05:
            return []
        if params.get("scope_type") == "sku" or params.get("sku_ids"):
            sku_ids = list(params.get("sku_ids") or [])
            ops.append({"op_type": "demand_bulk_adjust", "payload": {"scope_type": "sku", "sku_ids": sku_ids, "weeks": weeks, "pct": pct, "note": note}, "label": f"指定SKU需求 {pct:+.1f}%（{len(sku_ids)}个）", "source_item": item_id})
        elif "all" in cats or not cats:
            ops.append({"op_type": "demand_bulk_adjust", "payload": {"scope_type": "all", "weeks": weeks, "pct": pct, "note": note}, "label": f"需求整体 {pct:+.1f}%（{len(weeks)}周）", "source_item": item_id})
        else:
            for cat in cats:
                ops.append({"op_type": "demand_bulk_adjust", "payload": {"scope_type": "category", "scope_value": cat, "weeks": weeks, "pct": pct, "note": note}, "label": f"{cat}需求 {pct:+.1f}%（{len(weeks)}周）", "source_item": item_id})
        return ops

    if ft == "capacity":
        line = str(params.get("line_code") or "L4").upper()
        hours = float(params.get("hours") or 8.0)
        start_date = str(params.get("start_date") or "")
        dtype = str(params.get("down_type") or "突发故障")
        sp_pct = int(params.get("degraded_speed_pct") or 100)
        if not start_date:
            _, _, as_of = _week_axis(conn)
            start_date = as_of or date.today().isoformat()
        ops.append({
            "op_type": "aps_downtime_create",
            "payload": {
                "line_code": line, "down_type": dtype, "start_date": start_date,
                "impact_h": hours, "reason": note, "event_category": "SD", "source": "多因子沙箱",
                "degraded_speed_pct": sp_pct,
            },
            "label": f"{dtype}：{line} {start_date} ({hours:g}h)" if sp_pct == 100 else f"降速限产：{line} {start_date} ({sp_pct}%)",
            "source_item": item_id,
        })
        return ops

    if ft in ("utility_outage", "warehouse_env_limit"):
        hours = float(params.get("hours") or 4.0)
        start_date = str(params.get("start_date") or "")
        sp_pct = int(params.get("degraded_speed_pct") or (100 if ft == "utility_outage" else 75))
        dtype = "公用工程/限电群停" if ft == "utility_outage" else "爆仓/环保限产"
        if not start_date:
            _, _, as_of = _week_axis(conn)
            start_date = as_of or date.today().isoformat()
        lines_aff = list(params.get("affected_lines") or [])
        if not lines_aff and conn is not None:
            lines_aff = [str(r[0]) for r in conn.execute("SELECT line_code FROM production_lines ORDER BY line_code").fetchall()]
        for lc in (lines_aff or ["L1", "L2", "L3", "L4"]):
            ops.append({
                "op_type": "aps_downtime_create",
                "payload": {
                    "line_code": str(lc).upper(), "down_type": dtype, "start_date": start_date,
                    "impact_h": hours, "reason": note, "event_category": "SD", "source": "多因子沙箱",
                    "degraded_speed_pct": sp_pct,
                },
                "label": f"{dtype}：{lc} {start_date} ({hours:g}h)", "source_item": item_id,
            })
        return ops

    if ft == "supply":
        mid = str(params.get("material_id") or "M-003").upper()
        days = int(params.get("delay_days") or 2)
        ops.append({
            "op_type": "sop_material_delay",
            "payload": {"material_id": mid, "delay_days": days},
            "label": f"原料延迟：{mid} 推迟 {days} 天", "source_item": item_id,
        })
        return ops

    if ft == "cost":
        shock = float(params.get("cost_shock_pct") or 0.0)
        if abs(shock) < 0.05:
            return []
        ops.append({
            "op_type": "cost_shock_apply",
            "payload": {"cost_shock_pct": shock, "categories": cats, "note": note},
            "label": f"成本冲击：{_format_cats(cats)} 成本 {shock:+.1f}%", "source_item": item_id,
        })
        return ops

    return []


def build_all_item_ops(conn: Any, items: list[dict[str, Any]], *, factory: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it in items:
        if not it.get("enabled", True):
            continue
        out.extend(item_ops(conn, it, factory=factory))
    return out