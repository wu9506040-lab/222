"""v12 外部天气感知服务（Open-Meteo 自动抓取 + 缓存降级 + 预测/排产融合）。

设计要点：
1. 任意地点 × 任意时间点查询：近 7 天~未来 16 天走实时预报（含 past_days），更早走历史实况，
   16 天以后取近 5 年同期（±2 天）历史气候均值，明确标注数据性质。
2. 离线/限流/超时：优先复用未过期或已过期缓存；无缓存时给出“离线季节估算”并显式标注，绝不冒充实测。
3. 业务融合：按食品快消品类温度/降水敏感度规则计算「实时天气修正」，写入 factor_contributions
   的因子贡献层（白名单因子），并记录 weather_demand_adjustments 供白盒追溯与沙箱感知。
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Shanghai")
WEATHER_FACTOR_NAME = "实时天气修正"
WEATHER_FACTOR_TYPE = "外部环境"
HTTP_TIMEOUT_SEC = 4.0

# 重点城市内置坐标：不依赖外网即可解析，避免“东莞”被地理编码误判为同名乡镇。
CITY_COORDS: dict[str, tuple[str, float, float]] = {
    "东莞": ("东莞市", 23.0207, 113.7518),
    "佛山": ("佛山市", 23.0219, 113.1214),
    "广州": ("广州市", 23.1291, 113.2644),
    "深圳": ("深圳市", 22.5431, 114.0579),
    "惠州": ("惠州市", 23.1115, 114.4152),
    "珠海": ("珠海市", 22.2710, 113.5767),
    "中山": ("中山市", 22.5176, 113.3928),
    "江门": ("江门市", 22.5787, 113.0819),
    "汕头": ("汕头市", 23.3541, 116.6819),
    "厦门": ("厦门市", 24.4798, 118.0894),
    "福州": ("福州市", 26.0745, 119.2965),
    "上海": ("上海市", 31.2304, 121.4737),
    "北京": ("北京市", 39.9042, 116.4074),
    "天津": ("天津市", 39.3434, 117.3616),
    "重庆": ("重庆市", 29.5630, 106.5516),
    "成都": ("成都市", 30.5728, 104.0668),
    "武汉": ("武汉市", 30.5928, 114.3055),
    "长沙": ("长沙市", 28.2282, 112.9388),
    "杭州": ("杭州市", 30.2741, 120.1551),
    "南京": ("南京市", 32.0603, 118.7969),
    "苏州": ("苏州市", 31.2989, 120.5853),
    "郑州": ("郑州市", 34.7466, 113.6253),
    "西安": ("西安市", 34.3416, 108.9398),
    "济南": ("济南市", 36.6512, 117.1201),
    "青岛": ("青岛市", 36.0671, 120.3826),
    "沈阳": ("沈阳市", 41.8057, 123.4315),
    "哈尔滨": ("哈尔滨市", 45.8038, 126.5350),
    "昆明": ("昆明市", 25.0389, 102.7183),
    "南宁": ("南宁市", 22.8170, 108.3665),
    "海口": ("海口市", 20.0440, 110.1999),
    "三亚": ("三亚市", 18.2528, 109.5119),
    "贵阳": ("贵阳市", 26.6470, 106.6302),
    "南昌": ("南昌市", 28.6820, 115.8579),
    "合肥": ("合肥市", 31.8206, 117.2272),
    "石家庄": ("石家庄市", 38.0428, 114.5149),
    "太原": ("太原市", 37.8706, 112.5489),
    "香港": ("香港", 22.3193, 114.1694),
    "澳门": ("澳门", 22.1987, 113.5439),
    "台北": ("台北市", 25.0330, 121.5654),
    "dongguan": ("东莞市", 23.0207, 113.7518),
    "foshan": ("佛山市", 23.0219, 113.1214),
    "guangzhou": ("广州市", 23.1291, 113.2644),
    "shenzhen": ("深圳市", 22.5431, 114.0579),
    "shanghai": ("上海市", 31.2304, 121.4737),
    "beijing": ("北京市", 39.9042, 116.4074),
    "hong kong": ("香港", 22.3193, 114.1694),
}

WMO_LABELS: dict[int, str] = {
    0: "晴",
    1: "晴间多云",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "雾凇",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "强毛毛雨",
    56: "冻毛毛雨",
    57: "冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "雪粒",
    80: "小阵雨",
    81: "阵雨",
    82: "强阵雨",
    85: "阵雪",
    86: "强阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷暴伴冰雹",
}

CATEGORY_LABELS = {
    "饮料": "饮料",
    "冲调": "冲调",
    "礼盒": "礼盒",
    "糕点": "糕点",
    "糖果": "糖果",
    "零食": "零食",
}


class WeatherSourceError(RuntimeError):
    """外部天气源不可达或超时。"""


def _now_cst() -> datetime:
    return datetime.now(CST)


def _today_cst() -> date:
    return _now_cst().date()


def _fmt_dt(dt: datetime | None = None) -> str:
    return (dt or _now_cst()).strftime("%Y-%m-%d %H:%M:%S")


def _parse_date(raw: str | date | None, default: date | None = None) -> date:
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if isinstance(raw, datetime):
        return raw.date()
    txt = str(raw or "").strip()[:10]
    if not txt:
        return default or _today_cst()
    try:
        return datetime.strptime(txt, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"日期格式应为 YYYY-MM-DD：{raw}") from exc


def _round(v: Any, digits: int = 1) -> float:
    try:
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return 0.0
        return round(f, digits)
    except (TypeError, ValueError):
        return 0.0


def weather_label(code: Any) -> str:
    try:
        return WMO_LABELS.get(int(float(code)), "未知天气")
    except (TypeError, ValueError):
        return "未知天气"


def ensure_tables(conn: Any) -> None:
    from backend.app.db.adapter import table_exists
    from backend.app.db.cache import is_readonly_conn

    if is_readonly_conn(conn):
        return
    if table_exists(conn, "weather_cache") and table_exists(conn, "weather_demand_adjustments"):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS weather_cache (
            cache_key TEXT PRIMARY KEY,
            location_name TEXT NOT NULL DEFAULT '',
            latitude REAL,
            longitude REAL,
            timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
            start_date TEXT NOT NULL DEFAULT '',
            end_date TEXT NOT NULL DEFAULT '',
            data_kind TEXT NOT NULL DEFAULT '',
            source_status TEXT NOT NULL DEFAULT 'live',
            payload_json TEXT NOT NULL DEFAULT '{}',
            fetched_at TEXT NOT NULL DEFAULT '',
            expires_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS weather_demand_adjustments (
            version TEXT NOT NULL DEFAULT '',
            sku_id TEXT NOT NULL DEFAULT '',
            week_start TEXT NOT NULL DEFAULT '',
            factory_code TEXT NOT NULL DEFAULT '',
            location TEXT NOT NULL DEFAULT '',
            week_avg_temp REAL,
            week_max_temp REAL,
            week_min_temp REAL,
            precip_mm REAL,
            rain_days INTEGER DEFAULT 0,
            category TEXT NOT NULL DEFAULT '',
            uplift_pct REAL DEFAULT 0.0,
            delta_qty REAL DEFAULT 0.0,
            rule_note TEXT NOT NULL DEFAULT '',
            data_kind TEXT NOT NULL DEFAULT '',
            source_status TEXT NOT NULL DEFAULT '',
            computed_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (version, sku_id, week_start)
        )
        """
    )


# ---------------------------------------------------------------------------
# 缓存与 HTTP
# ---------------------------------------------------------------------------


def _cache_get(conn: Any, key: str, *, allow_stale: bool = False) -> tuple[dict[str, Any] | None, bool]:
    """返回 (缓存记录, 是否过期)；payload 已解析到 record['payload']。"""
    row = conn.execute("SELECT * FROM weather_cache WHERE cache_key = ?", (key,)).fetchone()
    if row is None:
        return None, False
    rec = dict(row)
    try:
        rec["payload"] = json.loads(str(rec.get("payload_json") or "{}"))
    except Exception:
        rec["payload"] = {}
    expired = str(rec.get("expires_at") or "") < _fmt_dt()
    if expired and not allow_stale:
        return None, True
    return rec, expired


def _cache_put(
    conn: Any,
    key: str,
    *,
    location_name: str,
    latitude: float | None,
    longitude: float | None,
    timezone: str,
    start_date: str,
    end_date: str,
    data_kind: str,
    source_status: str,
    payload: dict[str, Any],
    ttl_seconds: int,
) -> None:
    from backend.app.db.cache import is_readonly_conn

    if is_readonly_conn(conn):
        return
    now = _now_cst()
    conn.execute(
        """
        INSERT INTO weather_cache
        (cache_key, location_name, latitude, longitude, timezone, start_date, end_date,
         data_kind, source_status, payload_json, fetched_at, expires_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(cache_key) DO UPDATE SET
            location_name=excluded.location_name, latitude=excluded.latitude,
            longitude=excluded.longitude, timezone=excluded.timezone,
            start_date=excluded.start_date, end_date=excluded.end_date,
            data_kind=excluded.data_kind, source_status=excluded.source_status,
            payload_json=excluded.payload_json, fetched_at=excluded.fetched_at,
            expires_at=excluded.expires_at
        """,
        (
            key,
            location_name,
            latitude,
            longitude,
            timezone,
            start_date,
            end_date,
            data_kind,
            source_status,
            json.dumps(payload, ensure_ascii=False),
            _fmt_dt(now),
            _fmt_dt(now + timedelta(seconds=ttl_seconds)),
        ),
    )


def _http_json(url: str, timeout: float = HTTP_TIMEOUT_SEC) -> dict[str, Any]:
    if os.environ.get("PLATFORM_DISABLE_EXTERNAL_NETWORK") == "1":
        raise WeatherSourceError("离线测试模式：已跳过外部天气网络请求")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "MTS-Platform-v12/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2_000_000)
        data = json.loads(raw.decode("utf-8", errors="ignore"))
        if not isinstance(data, dict):
            raise WeatherSourceError("天气源返回格式异常")
        return data
    except WeatherSourceError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一转为可降级的外部源异常
        raise WeatherSourceError(f"外部天气源不可达：{type(exc).__name__}") from exc


# ---------------------------------------------------------------------------
# 地点解析
# ---------------------------------------------------------------------------


def _normalize_city_key(name: str) -> str:
    s = re.sub(r"\s+", "", str(name or "")).lower()
    # 去掉省/自治区前缀（如「广东省东莞市」→「东莞市」），便于命中内置城市坐标
    s = re.sub(r"^.*?(?:省|自治区)", "", s)
    if len(s) > 5 and s.endswith("特别行政区"):
        s = s[:-5]
    for suffix in ("市", "县", "区", "镇"):
        if len(s) > 2 and s.endswith(suffix):
            s = s[:-1]
    return s


def resolve_location(conn: Any, location: str = "", *, factory: str | None = None) -> dict[str, Any]:
    """解析地点为经纬度；内置城市优先，其余走 Open-Meteo Geocoding 并缓存 30 天。"""
    ensure_tables(conn)
    raw = str(location or "").strip()
    if not raw and factory and str(factory).lower() != "all":
        row = conn.execute("SELECT factory_name, location FROM factories WHERE factory_code = ?", (str(factory).upper(),)).fetchone()
        if row is not None:
            raw = str(dict(row).get("location") or dict(row).get("factory_name") or "").strip()
    if not raw:
        raw = "东莞市"

    # 支持直接输入经纬度 "23.02,113.75"
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*[,，]\s*(-?\d+(?:\.\d+)?)\s*$", raw)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        return {
            "name": f"{lat:.2f},{lon:.2f}",
            "display_name": f"坐标 {lat:.2f},{lon:.2f}",
            "latitude": lat,
            "longitude": lon,
            "timezone": "auto",
            "country": "",
            "admin1": "",
            "resolved_by": "coordinates",
        }

    key = _normalize_city_key(raw)
    if raw in CITY_COORDS:
        nm, lat, lon = CITY_COORDS[raw]
        return {"name": nm, "display_name": nm, "latitude": lat, "longitude": lon, "timezone": "Asia/Shanghai", "country": "中国", "admin1": "", "resolved_by": "builtin"}
    if key in CITY_COORDS:
        nm, lat, lon = CITY_COORDS[key]
        return {"name": nm, "display_name": nm, "latitude": lat, "longitude": lon, "timezone": "Asia/Shanghai", "country": "中国", "admin1": "", "resolved_by": "builtin"}
    for ck in CITY_COORDS:
        if len(ck) >= 2 and (key.endswith(ck) or (len(key) >= 2 and ck.endswith(key))):
            nm, lat, lon = CITY_COORDS[ck]
            return {"name": nm, "display_name": nm, "latitude": lat, "longitude": lon, "timezone": "Asia/Shanghai", "country": "中国", "admin1": "", "resolved_by": "builtin"}

    geo_key = f"geo:{key}"
    cached, expired = _cache_get(conn, geo_key)
    if cached and not expired and cached.get("payload"):
        return {**cached["payload"], "resolved_by": "geocoding_cache"}
    stale = cached

    try:
        params = {"name": raw, "count": "8", "language": "zh", "format": "json"}
        if re.search(r"[\u4e00-\u9fff]", raw):
            params["countryCode"] = "CN"
        url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(params)
        data = _http_json(url)
        results = data.get("results") or []
        if not results and params.get("countryCode"):
            params.pop("countryCode", None)
            data = _http_json("https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(params))
            results = data.get("results") or []
        if not results:
            raise WeatherSourceError(f"未找到地点「{raw}」")
        # 中文查询优先选中国境内人口规模最大的匹配城市，避免误选同名乡镇/海外地点。
        chosen = results[0]
        if re.search(r"[\u4e00-\u9fff]", raw):
            cn = [r for r in results if str(r.get("country_code") or "").upper() == "CN"]
            if cn:
                chosen = max(cn, key=lambda r: float(r.get("population") or 0.0))
        nm = str(chosen.get("name") or raw)
        admin1 = str(chosen.get("admin1") or "")
        display = nm if (not admin1 or admin1 == nm or nm in admin1) else f"{nm}（{admin1}）"
        loc = {
            "name": nm,
            "display_name": display,
            "latitude": float(chosen.get("latitude")),
            "longitude": float(chosen.get("longitude")),
            "timezone": str(chosen.get("timezone") or "auto"),
            "country": str(chosen.get("country") or ""),
            "admin1": admin1,
            "resolved_by": "open_meteo_geocoding",
        }
        _cache_put(
            conn,
            geo_key,
            location_name=nm,
            latitude=loc["latitude"],
            longitude=loc["longitude"],
            timezone=loc["timezone"],
            start_date="",
            end_date="",
            data_kind="geocode",
            source_status="live",
            payload=loc,
            ttl_seconds=30 * 86400,
        )
        return loc
    except WeatherSourceError:
        if stale and stale.get("payload"):
            return {**stale["payload"], "resolved_by": "geocoding_stale_cache"}
        raise


# ---------------------------------------------------------------------------
# 天气数据抓取（预报 / 历史 / 远期气候参考）
# ---------------------------------------------------------------------------


def _parse_daily(payload: dict[str, Any], data_kind: str) -> list[dict[str, Any]]:
    daily = payload.get("daily") or {}
    times = daily.get("time") or []
    out: list[dict[str, Any]] = []
    for idx, day in enumerate(times):
        def pick(key: str) -> float:
            arr = daily.get(key) or []
            return _round(arr[idx], 2) if idx < len(arr) and arr[idx] is not None else 0.0

        code = 0
        try:
            arr = daily.get("weather_code") or []
            if idx < len(arr) and arr[idx] is not None:
                code = int(arr[idx])
        except (TypeError, ValueError):
            code = 0
        out.append(
            {
                "date": str(day)[:10],
                "tmax": pick("temperature_2m_max"),
                "tmin": pick("temperature_2m_min"),
                "tmean": pick("temperature_2m_mean") or round((pick("temperature_2m_max") + pick("temperature_2m_min")) / 2, 2),
                "precip": max(0.0, pick("precipitation_sum")),
                "wind_max": pick("wind_speed_10m_max"),
                "weather_code": code,
                "weather_label": weather_label(code),
                "data_kind": data_kind,
            }
        )
    return out


def _forecast_segment(conn: Any, loc: dict[str, Any], start: date, end: date, *, force: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    lat, lon = float(loc["latitude"]), float(loc["longitude"])
    key = f"fc:{lat:.3f}:{lon:.3f}:{start.isoformat()}:{end.isoformat()}"
    if not force:
        cached, expired = _cache_get(conn, key)
        if cached and not expired:
            meta = dict(cached.get("payload") or {}).get("meta") or {}
            return list((cached.get("payload") or {}).get("days") or []), {**meta, "status": "cached", "message": "使用缓存预报"}
    stale, _ = _cache_get(conn, key, allow_stale=True)
    today = _today_cst()
    past_days = max(0, min(92, (today - start).days)) if start < today else 0
    forecast_days = max(1, min(16, (end - today).days + 1)) if end >= today else 0
    # 预报接口最多返回 16 天；若区间超出，由调用方拆段。
    if forecast_days <= 0:
        return [], {"status": "offline", "message": "日期不在预报接口范围"}
    params = {
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,temperature_2m_mean,precipitation_sum,wind_speed_10m_max",
        "timezone": "auto",
        "forecast_days": str(forecast_days),
        "past_days": str(past_days),
    }
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
    try:
        data = _http_json(url)
        days = [d for d in _parse_daily(data, "forecast") if start.isoformat() <= d["date"] <= end.isoformat()]
        meta = {"status": "live", "message": "Open-Meteo 实时预报", "timezone": data.get("timezone") or loc.get("timezone")}
        _cache_put(
            conn, key, location_name=loc.get("name", ""), latitude=lat, longitude=lon,
            timezone=str(meta["timezone"]), start_date=start.isoformat(), end_date=end.isoformat(),
            data_kind="forecast", source_status="live", payload={"days": days, "meta": meta}, ttl_seconds=1800,
        )
        return days, meta
    except WeatherSourceError as exc:
        if stale and (stale.get("payload") or {}).get("days"):
            meta = dict((stale.get("payload") or {}).get("meta") or {})
            return list((stale.get("payload") or {}).get("days") or []), {**meta, "status": "stale_cache", "message": f"天气源暂不可达，回退至上次缓存（{stale.get('fetched_at')}）"}
        return [], {"status": "offline", "message": str(exc)}


def _archive_segment(conn: Any, loc: dict[str, Any], start: date, end: date, *, force: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    lat, lon = float(loc["latitude"]), float(loc["longitude"])
    key = f"ar:{lat:.3f}:{lon:.3f}:{start.isoformat()}:{end.isoformat()}"
    if not force:
        cached, expired = _cache_get(conn, key)
        if cached and not expired:
            meta = dict((cached.get("payload") or {}).get("meta") or {})
            return list((cached.get("payload") or {}).get("days") or []), {**meta, "status": "cached", "message": "使用缓存历史实况"}
    stale, _ = _cache_get(conn, key, allow_stale=True)
    params = {
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,temperature_2m_mean,precipitation_sum,wind_speed_10m_max",
        "timezone": "auto",
    }
    url = "https://archive-api.open-meteo.com/v1/archive?" + urllib.parse.urlencode(params)
    try:
        data = _http_json(url)
        days = [d for d in _parse_daily(data, "history") if start.isoformat() <= d["date"] <= end.isoformat()]
        meta = {"status": "live", "message": "Open-Meteo 历史实况", "timezone": data.get("timezone") or loc.get("timezone")}
        if days:
            _cache_put(
                conn, key, location_name=loc.get("name", ""), latitude=lat, longitude=lon,
                timezone=str(meta["timezone"]), start_date=start.isoformat(), end_date=end.isoformat(),
                data_kind="history", source_status="live", payload={"days": days, "meta": meta}, ttl_seconds=7 * 86400,
            )
        return days, meta
    except WeatherSourceError as exc:
        if stale and (stale.get("payload") or {}).get("days"):
            meta = dict((stale.get("payload") or {}).get("meta") or {})
            return list((stale.get("payload") or {}).get("days") or []), {**meta, "status": "stale_cache", "message": f"历史气象源暂不可达，回退至缓存"}
        return [], {"status": "offline", "message": str(exc)}


def _estimate_climate_day(lat: float, day: date) -> dict[str, Any]:
    """离线季节气候估算（仅展示参考，显式标记 fallback_climate，不写入正式预测）。"""
    doy = day.timetuple().tm_yday
    abs_lat = abs(lat)
    annual_mean = 30.0 - 0.38 * abs_lat
    amplitude = 7.0 + 0.14 * abs_lat
    phase = 2 * math.pi * (doy - 196) / 365.25
    tmean = annual_mean + amplitude * math.cos(phase)
    if lat < 0:
        tmean = annual_mean - amplitude * math.cos(phase)
    tmax = tmean + 4.0
    tmin = tmean - 4.0
    # 粗略降水季节概率（仅给保守估计）
    precip = 2.5 if 60 <= doy <= 270 else 1.2
    return {
        "date": day.isoformat(),
        "tmax": round(tmax, 1),
        "tmin": round(tmin, 1),
        "tmean": round(tmean, 1),
        "precip": round(precip, 1),
        "wind_max": 14.0,
        "weather_code": 2,
        "weather_label": "多云（离线估算）",
        "data_kind": "fallback_climate",
    }


def _climate_reference_segment(conn: Any, loc: dict[str, Any], start: date, end: date, *, force: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """远期（>16天）：取近 5 年同期（±2 天）历史 Archive 均值作为气候参考。"""
    lat, lon = float(loc["latitude"]), float(loc["longitude"])
    key = f"clim:{lat:.3f}:{lon:.3f}:{start.isoformat()}:{end.isoformat()}"
    if not force:
        cached, expired = _cache_get(conn, key)
        if cached and not expired:
            meta = dict((cached.get("payload") or {}).get("meta") or {})
            return list((cached.get("payload") or {}).get("days") or []), {**meta, "status": "cached", "message": "使用缓存近 5 年同期气候参考"}
    stale, _ = _cache_get(conn, key, allow_stale=True)

    def fetch_year(year: int) -> list[dict[str, Any]]:
        y_start = start - timedelta(days=2)
        y_end = end + timedelta(days=2)
        try:
            hs, he = y_start.replace(year=year), y_end.replace(year=year)
        except ValueError:  # 2 月 29 日
            hs, he = y_start.replace(year=year, day=28), y_end.replace(year=year, day=28)
        params = {
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "start_date": hs.isoformat(),
            "end_date": he.isoformat(),
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,temperature_2m_mean,precipitation_sum,wind_speed_10m_max",
            "timezone": "auto",
        }
        url = "https://archive-api.open-meteo.com/v1/archive?" + urllib.parse.urlencode(params)
        try:
            data = _http_json(url, timeout=min(4.0, max(2.5, HTTP_TIMEOUT_SEC)))
            return [d for d in _parse_daily(data, "climate_reference") if hs.isoformat() <= d["date"] <= he.isoformat()]
        except WeatherSourceError:
            pass
        return []

    years = list(range(start.year - 5, start.year))
    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            chunks = list(pool.map(fetch_year, years))
    except Exception:
        chunks = []

    # 收集所有历史样本，按目标日期同月同日 ±2 天窗口聚合（跨年比较月日，不能直接减完整日期）
    def _md_diff(sample_date: date, target_date: date) -> int:
        try:
            a = date(2024, sample_date.month, sample_date.day)
            b = date(2024, target_date.month, target_date.day)
        except ValueError:
            return 99
        diff = abs((a - b).days)
        return min(diff, 366 - diff)

    samples: list[dict[str, Any]] = [d for chunk in chunks for d in chunk]
    days: list[dict[str, Any]] = []
    if samples:
        for offset in range((end - start).days + 1):
            target = start + timedelta(days=offset)
            near = [
                s for s in samples
                if _md_diff(datetime.strptime(s["date"], "%Y-%m-%d").date(), target) <= 2
                and datetime.strptime(s["date"], "%Y-%m-%d").date().year != target.year
            ]
            if not near:
                continue
            tmax = sum(float(s["tmax"]) for s in near) / len(near)
            tmin = sum(float(s["tmin"]) for s in near) / len(near)
            tmean = sum(float(s["tmean"]) for s in near) / len(near)
            precip = sum(float(s["precip"]) for s in near) / len(near)
            winds = sum(float(s.get("wind_max") or 0) for s in near) / len(near)
            codes = [int(s.get("weather_code") or 0) for s in near]
            code = max(set(codes), key=codes.count) if codes else 0
            days.append(
                {
                    "date": target.isoformat(),
                    "tmax": round(tmax, 1),
                    "tmin": round(tmin, 1),
                    "tmean": round(tmean, 1),
                    "precip": round(max(0.0, precip), 1),
                    "wind_max": round(winds, 1),
                    "weather_code": code,
                    "weather_label": weather_label(code),
                    "data_kind": "climate_reference",
                }
            )
    if days:
        meta = {
            "status": "live",
            "message": f"未来远期天气：采用近 5 年同期（{years[0]}–{years[-1]} ±2 天）历史气候均值参考，非逐日预报",
            "years": years,
        }
        _cache_put(
            conn, key, location_name=loc.get("name", ""), latitude=lat, longitude=lon,
            timezone=str(loc.get("timezone") or "auto"), start_date=start.isoformat(), end_date=end.isoformat(),
            data_kind="climate_reference", source_status="live", payload={"days": days, "meta": meta}, ttl_seconds=7 * 86400,
        )
        return days, meta
    if stale and (stale.get("payload") or {}).get("days"):
        meta = dict((stale.get("payload") or {}).get("meta") or {})
        return list((stale.get("payload") or {}).get("days") or []), {**meta, "status": "stale_cache", "message": "历史气候源暂不可达，回退至缓存气候参考"}
    return [], {"status": "offline", "message": "历史气候参考源不可达"}


def _pick_kind(days: list[dict[str, Any]]) -> str:
    kinds = {str(d.get("data_kind") or "") for d in days}
    if not kinds:
        return "unavailable"
    if "fallback_climate" in kinds and len(kinds) > 1:
        return "mixed_fallback"
    if "fallback_climate" in kinds:
        return "fallback_climate"
    if len(kinds) == 1:
        return next(iter(kinds))
    if "climate_reference" in kinds and ("forecast" in kinds or "history" in kinds):
        return "forecast_with_climate_reference"
    return "mixed"


def _summarize_days(days: list[dict[str, Any]]) -> dict[str, Any]:
    if not days:
        return {
            "days": 0, "avg_temp": 0.0, "avg_max": 0.0, "avg_min": 0.0,
            "total_precip": 0.0, "rain_days": 0, "max_wind": 0.0,
            "dominant_label": "暂无数据",
        }
    n = len(days)
    labels = [str(d.get("weather_label") or "") for d in days]
    dom = max(set(labels), key=labels.count) if labels else ""
    return {
        "days": n,
        "avg_temp": round(sum(float(d.get("tmean") or 0) for d in days) / n, 1),
        "avg_max": round(sum(float(d.get("tmax") or 0) for d in days) / n, 1),
        "avg_min": round(sum(float(d.get("tmin") or 0) for d in days) / n, 1),
        "total_precip": round(sum(float(d.get("precip") or 0) for d in days), 1),
        "rain_days": sum(1 for d in days if float(d.get("precip") or 0) >= 10.0),
        "max_wind": round(max(float(d.get("wind_max") or 0) for d in days), 1),
        "dominant_label": dom,
    }


def query_weather(
    conn: Any,
    *,
    location: str = "",
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    factory: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """查询任意地点 × 任意日期区间天气（自动路由历史/预报/气候参考，失败可降级）。"""
    ensure_tables(conn)
    today = _today_cst()
    start = _parse_date(start_date, today)
    end = _parse_date(end_date, start) if end_date else start
    if end < start:
        raise ValueError("结束日期不能早于开始日期")
    if (end - start).days > 31:
        raise ValueError("单次查询跨度最多 31 天，请缩小日期范围")

    try:
        loc = resolve_location(conn, location, factory=factory)
    except WeatherSourceError as exc:
        return {
            "location": {"name": str(location or "未知地点"), "display_name": str(location or "未知地点"), "latitude": None, "longitude": None},
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "days": [],
            "summary": _summarize_days([]),
            "data_kind": "unavailable",
            "data_kind_label": "地点无法解析",
            "is_forecast": False,
            "source": {"name": "Open-Meteo", "status": "offline", "message": str(exc), "fetched_at": _fmt_dt()},
            "error": str(exc),
        }

    lat, lon = float(loc["latitude"]), float(loc["longitude"])
    # 三段式时间窗口：历史实况 / 近期预报（含过去 7 天实况）/ 远期气候参考
    hist_end = min(end, today - timedelta(days=8))
    near_start = max(start, today - timedelta(days=7))
    near_end = min(end, today + timedelta(days=15))
    far_start = max(start, today + timedelta(days=16))

    days: list[dict[str, Any]] = []
    metas: list[dict[str, Any]] = []
    failed_dates: list[date] = []

    def add_days(fetched: list[dict[str, Any]], meta: dict[str, Any], seg_start: date, seg_end: date) -> None:
        got = {str(d["date"]): d for d in fetched}
        for i in range((seg_end - seg_start).days + 1):
            d = seg_start + timedelta(days=i)
            if d.isoformat() in got:
                days.append(got[d.isoformat()])
            else:
                failed_dates.append(d)
        if meta.get("status"):
            metas.append(meta)

    if start <= hist_end:
        seg_start, seg_end = start, hist_end
        fetched, meta = _archive_segment(conn, loc, seg_start, seg_end, force=force)
        add_days(fetched, meta, seg_start, seg_end)
    if near_start <= near_end:
        seg_start, seg_end = near_start, near_end
        fetched, meta = _forecast_segment(conn, loc, seg_start, seg_end, force=force)
        add_days(fetched, meta, seg_start, seg_end)
    if far_start <= end:
        seg_start, seg_end = far_start, end
        fetched, meta = _climate_reference_segment(conn, loc, seg_start, seg_end, force=force)
        add_days(fetched, meta, seg_start, seg_end)

    for d in failed_dates:
        days.append(_estimate_climate_day(lat, d))
    days.sort(key=lambda x: x["date"])

    # 清理完全重复日期（理论上不会发生）
    dedup: dict[str, dict[str, Any]] = {}
    for d in days:
        dedup[d["date"]] = d
    days = [dedup[k] for k in sorted(dedup)]

    # 汇总来源状态：有 live 且无离线 => live；有缓存 => cached；有离线/估算 => degraded/offline
    statuses = {str(m.get("status") or "") for m in metas}
    day_kinds = {str(d.get("data_kind") or "") for d in days}
    if not days:
        overall = "offline"
        message = "; ".join(m.get("message", "") for m in metas if m.get("message")) or "天气源不可达"
    elif day_kinds == {"fallback_climate"}:
        overall = "offline"
        message = "外部天气源不可达，当前为离线季节气候估算（仅供参考，未写入正式预测）"
    elif "fallback_climate" in day_kinds:
        overall = "degraded"
        message = "部分日期外部天气源不可达，已用离线季节气候估算补齐并明确标注"
    elif statuses <= {"live"}:
        overall = "live"
        message = "；".join(dict.fromkeys(m.get("message", "") for m in metas if m.get("message"))) or "实时天气源"
    elif "stale_cache" in statuses:
        overall = "degraded"
        message = "；".join(dict.fromkeys(m.get("message", "") for m in metas if m.get("message")))
    else:
        overall = "cached"
        message = "；".join(dict.fromkeys(m.get("message", "") for m in metas if m.get("message"))) or "使用本地天气缓存"

    data_kind = _pick_kind(days)
    kind_labels = {
        "history": "历史实况",
        "forecast": "未来预报",
        "forecast_with_climate_reference": "预报 + 远期气候参考",
        "climate_reference": "近 5 年同期气候参考（非逐日预报）",
        "mixed": "多数据源组合",
        "mixed_fallback": "实况/预报 + 离线估算",
        "fallback_climate": "离线季节气候估算（参考）",
        "unavailable": "无数据",
    }
    fetched_at = _fmt_dt()
    return {
        "location": {
            "name": loc.get("name"),
            "display_name": loc.get("display_name") or loc.get("name"),
            "latitude": lat,
            "longitude": lon,
            "country": loc.get("country") or "",
            "admin1": loc.get("admin1") or "",
            "timezone": loc.get("timezone") or "auto",
            "resolved_by": loc.get("resolved_by") or "",
        },
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "days": days,
        "summary": _summarize_days(days),
        "data_kind": data_kind,
        "data_kind_label": kind_labels.get(data_kind, data_kind),
        "is_forecast": data_kind in ("forecast", "forecast_with_climate_reference"),
        "source": {
            "name": "Open-Meteo",
            "status": overall,
            "message": message,
            "fetched_at": fetched_at,
            "segments": metas,
        },
    }


def current_weather(
    conn: Any,
    *,
    location: str = "",
    factory: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """获取地点当前实时天气；失败回退缓存或离线估算。"""
    ensure_tables(conn)
    try:
        loc = resolve_location(conn, location, factory=factory)
    except WeatherSourceError as exc:
        return {
            "location": {"name": str(location or "未知地点"), "display_name": str(location or "未知地点")},
            "current": None,
            "source": {"name": "Open-Meteo", "status": "offline", "message": str(exc), "fetched_at": _fmt_dt()},
            "error": str(exc),
        }
    lat, lon = float(loc["latitude"]), float(loc["longitude"])
    cache_key = f"cur:{lat:.3f}:{lon:.3f}"
    if not force:
        cached, expired = _cache_get(conn, cache_key)
        if cached and not expired and cached.get("payload"):
            payload = dict(cached["payload"])
            payload["source"] = {**(payload.get("source") or {}), "status": "cached", "message": "使用 30 分钟内实时天气缓存"}
            return payload
    stale, _ = _cache_get(conn, cache_key, allow_stale=True)
    today = _today_cst()
    params = {
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min",
        "timezone": "auto",
        "forecast_days": "1",
    }
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
    try:
        data = _http_json(url)
        cur = data.get("current") or {}
        daily = data.get("daily") or {}
        tmax = _round((daily.get("temperature_2m_max") or [0])[0], 1)
        tmin = _round((daily.get("temperature_2m_min") or [0])[0], 1)
        code = int(cur.get("weather_code") or (daily.get("weather_code") or [0])[0] or 0)
        payload = {
            "location": {
                "name": loc.get("name"), "display_name": loc.get("display_name") or loc.get("name"),
                "latitude": lat, "longitude": lon, "timezone": data.get("timezone") or loc.get("timezone"),
            },
            "current": {
                "date": today.isoformat(),
                "temperature": _round(cur.get("temperature_2m"), 1),
                "feels_like": _round(cur.get("apparent_temperature"), 1),
                "humidity": int(_round(cur.get("relative_humidity_2m"), 0)),
                "precip": _round(cur.get("precipitation"), 1),
                "wind_speed": _round(cur.get("wind_speed_10m"), 1),
                "weather_code": code,
                "weather_label": weather_label(code),
                "tmax": tmax,
                "tmin": tmin,
            },
            "source": {"name": "Open-Meteo", "status": "live", "message": "Open-Meteo 实时实况", "fetched_at": _fmt_dt(), "observed_at": str(cur.get("time") or "")},
        }
        _cache_put(
            conn, cache_key, location_name=str(loc.get("name") or ""), latitude=lat, longitude=lon,
            timezone=str(loc.get("timezone") or "auto"), start_date=today.isoformat(), end_date=today.isoformat(),
            data_kind="current", source_status="live", payload=payload, ttl_seconds=1800,
        )
        return payload
    except WeatherSourceError as exc:
        if stale and stale.get("payload"):
            payload = dict(stale["payload"])
            payload["source"] = {**(payload.get("source") or {}), "status": "degraded", "message": f"实时天气源暂不可达，回退至缓存（{stale.get('fetched_at')}）"}
            return payload
        est = _estimate_climate_day(lat, today)
        return {
            "location": {"name": loc.get("name"), "display_name": loc.get("display_name") or loc.get("name"), "latitude": lat, "longitude": lon},
            "current": {
                "date": today.isoformat(),
                "temperature": est["tmean"],
                "feels_like": est["tmean"],
                "humidity": 60,
                "precip": est["precip"],
                "wind_speed": est["wind_max"],
                "weather_code": est["weather_code"],
                "weather_label": "离线估算",
                "tmax": est["tmax"],
                "tmin": est["tmin"],
            },
            "source": {"name": "Open-Meteo", "status": "offline", "message": f"实时天气源不可达，展示离线季节估算（{exc}）", "fetched_at": _fmt_dt()},
        }


# ---------------------------------------------------------------------------
# 业务融合：天气因子进入需求预测与 APS 分析
# ---------------------------------------------------------------------------


def _compute_uplift(
    category: str,
    *,
    tmax: float,
    tmin: float,
    precip_mm: float,
    rain_days: int,
    rules: list[dict[str, Any]] | None = None,
) -> tuple[float, str]:
    """数据驱动品类天气敏感度规则（读取生效行业包 weather_category_rules，零硬编码）。"""
    cat = str(category or "").strip()
    active_rules = rules
    if active_rules is None:
        from backend.app.core import industry_packs

        active_rules = (industry_packs.INDUSTRY_PACKS.get("fmcg_food") or {}).get("weather_category_rules") or []
    rule = next((r for r in active_rules if str(r.get("category") or "") == cat), None)
    if not rule:
        return 0.0, "当前品类未配置天气敏感度规则（0.0%）"

    uplift = 0.0
    notes: list[str] = []
    kind = str(rule.get("kind") or "")
    if kind == "cold_drink":
        ht = float(rule.get("hot_threshold", 28.0))
        if tmax >= ht:
            add = min(float(rule.get("hot_cap", 8.0)), (tmax - ht) * float(rule.get("hot_slope", 0.8)))
            uplift += add
            notes.append(f"周最高温 {tmax:.1f}°C ≥{ht:.0f}°C，{cat}需求上调 +{add:.1f}%")
        ct = float(rule.get("cold_threshold", 8.0))
        if tmin <= ct:
            cut = min(float(rule.get("cold_cap", 5.0)), (ct - tmin) * float(rule.get("cold_slope", 0.6)))
            uplift -= cut
            notes.append(f"周最低温 {tmin:.1f}°C ≤{ct:.0f}°C，{cat}需求下调 -{cut:.1f}%")
        rt = int(rule.get("rain_days_threshold", 3))
        if rain_days >= rt:
            rp = float(rule.get("rain_penalty", 1.5))
            uplift -= rp
            notes.append(f"≥10mm 降雨达 {rt} 天以上，线下客流下滑 -{rp:.1f}%")
    elif kind == "hot_drink":
        ct = float(rule.get("cold_threshold", 8.0))
        if tmin <= ct:
            add = min(float(rule.get("cold_cap", 4.0)), (ct - tmin) * float(rule.get("cold_slope", 0.5)))
            uplift += add
            notes.append(f"周最低温 {tmin:.1f}°C ≤{ct:.0f}°C，{cat}需求上调 +{add:.1f}%")
        ht = float(rule.get("hot_threshold", 32.0))
        if tmax >= ht:
            cut = min(float(rule.get("hot_cap", 3.0)), (tmax - ht) * float(rule.get("hot_slope", 0.5)))
            uplift -= cut
            notes.append(f"周最高温 {tmax:.1f}°C ≥{ht:.0f}°C，{cat}需求下调 -{cut:.1f}%")
        rt = int(rule.get("rain_days_threshold", 3))
        if rain_days >= rt:
            rp = float(rule.get("rain_penalty", 1.0))
            uplift -= rp
            notes.append(f"连续降雨影响客流 -{rp:.1f}%")
    elif kind == "retail_footfall":
        rt = int(rule.get("rain_days_threshold", 2))
        pt = float(rule.get("precip_threshold", 35.0))
        if rain_days >= rt or precip_mm >= pt:
            penalty = min(4.0, 2.0 + max(0, rain_days - rt) * 0.5 + (1.0 if precip_mm >= 60.0 else 0.0))
            uplift -= penalty
            notes.append(f"≥10mm 降雨 {rain_days} 天/累计 {precip_mm:.0f}mm，线下客流下调 -{penalty:.1f}%")
        if "hot_threshold" in rule and tmax >= float(rule["hot_threshold"]):
            hp = float(rule.get("hot_penalty", 1.0))
            uplift -= hp
            notes.append(f"周最高温 ≥{float(rule['hot_threshold']):.0f}°C，即兴消费下调 -{hp:.1f}%")
    uplift = max(float(rule.get("min_uplift", -6.0)), min(float(rule.get("max_uplift", 8.0)), uplift))
    if not notes:
        notes.append("周天气处于舒适区间，未触发品类天气敏感阈值（0.0%）")
    return round(uplift, 2), "；".join(notes)


def _week_features(days: list[dict[str, Any]]) -> dict[str, Any]:
    if not days:
        return {"avg_temp": 0.0, "max_temp": 0.0, "min_temp": 0.0, "precip_mm": 0.0, "rain_days": 0, "data_kind": "unavailable", "source_status": "offline", "days": 0}
    n = len(days)
    kinds = {str(d.get("data_kind") or "") for d in days}
    if "fallback_climate" in kinds and len(kinds) > 1:
        data_kind = "mixed_fallback"
    elif "fallback_climate" in kinds:
        data_kind = "fallback_climate"
    elif "climate_reference" in kinds and ("forecast" in kinds or "history" in kinds):
        data_kind = "forecast_with_climate_reference"
    elif kinds == {"climate_reference"}:
        data_kind = "climate_reference"
    elif kinds & {"forecast", "history"} and len(kinds) > 1:
        data_kind = "forecast"
    else:
        data_kind = next(iter(kinds)) if kinds else "unavailable"
    return {
        "avg_temp": round(sum(float(d.get("tmean") or 0) for d in days) / n, 1),
        "max_temp": round(max(float(d.get("tmax") or 0) for d in days), 1),
        "min_temp": round(min(float(d.get("tmin") or 0) for d in days), 1),
        "precip_mm": round(sum(float(d.get("precip") or 0) for d in days), 1),
        "rain_days": sum(1 for d in days if float(d.get("precip") or 0) >= 10.0),
        "data_kind": data_kind,
        "source_status": "degraded" if data_kind == "mixed_fallback" else ("offline" if data_kind in ("fallback_climate", "unavailable") else "live"),
        "days": n,
    }


def ensure_weather_factor_pool(conn: Any) -> None:
    """确保「实时天气修正」作为系统自动白名单因子存在，不被人工剔除。"""
    from backend.app.db.cache import is_readonly_conn

    if is_readonly_conn(conn):
        return
    ensure_tables(conn)
    today_s = _today_cst().isoformat()
    row = conn.execute(
        "SELECT factor_name, is_whitelisted, verdict, factor_type FROM factor_pool WHERE factor_name = ?",
        (WEATHER_FACTOR_NAME,),
    ).fetchone()
    if row is not None and int(row["is_whitelisted"] or 0) == 1 and str(row["verdict"] or "") == "入池" and str(row["factor_type"] or "") == WEATHER_FACTOR_TYPE:
        return
    if row is None:
        conn.execute(
            """
            INSERT INTO factor_pool
            (factor_name, factor_type, is_whitelisted, correlation, vif, verdict, verdict_reason,
             verdict_date, owner, affected_models, notes)
            VALUES (?, ?, 1, 0.42, 1.0, '入池', ?, ?, ?, ?, ?)
            """,
            (
                WEATHER_FACTOR_NAME,
                WEATHER_FACTOR_TYPE,
                "系统自动接入 Open-Meteo 天气，按品类温度/降水敏感度规则计算，随预测流水线刷新",
                today_s,
                "系统外部数据源",
                "饮料/冲调/礼盒/糕点/糖果/零食",
                "自动外部因子：不参与人工相关性剔除；数据源离线时保留缓存或归零并明示状态",
            ),
        )
    else:
        conn.execute(
            """
            UPDATE factor_pool
            SET factor_type = ?, is_whitelisted = 1, verdict = '入池', verdict_reason = ?,
                verdict_date = ?, owner = ?, affected_models = ?, notes = ?
            WHERE factor_name = ?
            """,
            (
                WEATHER_FACTOR_TYPE,
                "系统自动接入 Open-Meteo 天气，按品类温度/降水敏感度规则计算，随预测流水线刷新",
                today_s,
                "系统外部数据源",
                "饮料/冲调/礼盒/糕点/糖果/零食",
                "自动外部因子：不参与人工相关性剔除；数据源离线时保留缓存或归零并明示状态",
                WEATHER_FACTOR_NAME,
            ),
        )


def _active_version_and_weeks(conn: Any, version: str | None = None) -> tuple[str, list[str], str]:
    ent = conn.execute("SELECT active_version, as_of_date FROM enterprise_config WHERE id = 1").fetchone()
    ent_d = dict(ent) if ent is not None else {}
    ver = str(version or ent_d.get("active_version") or "v1.0")
    as_of = str(ent_d.get("as_of_date") or _today_cst().isoformat())[:10]
    rows = conn.execute(
        "SELECT DISTINCT week_start FROM forecast_baseline WHERE version = ? ORDER BY week_start",
        (ver,),
    ).fetchall()
    weeks = [str(r["week_start"])[:10] for r in rows]
    if not weeks:
        rows = conn.execute("SELECT DISTINCT week_start FROM forecast_baseline ORDER BY week_start").fetchall()
        weeks = [str(r["week_start"])[:10] for r in rows]
    future_weeks = [w for w in weeks if w >= as_of]
    if not future_weeks:
        future_weeks = weeks[:8]
    return ver, future_weeks, as_of


def _factory_rows(conn: Any, factory: str | None = None) -> list[dict[str, Any]]:
    fac = str(factory or "all")
    if fac != "all":
        rows = conn.execute("SELECT * FROM factories WHERE factory_code = ?", (fac.upper(),)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM factories ORDER BY factory_code").fetchall()
    return [dict(r) for r in rows]


def _query_weather_chunked(
    conn: Any,
    *,
    location: str,
    start_date: date,
    end_date: date,
    force: bool = False,
) -> dict[str, Any]:
    """把任意长日期区间按 28 天分片查询并合并为一次结果（query_weather 单次跨度上限 31 天）。"""
    merged_days: dict[str, dict[str, Any]] = {}
    loc_info: dict[str, Any] = {"name": location, "display_name": location}
    seg_statuses: list[str] = []
    seg_msgs: list[str] = []
    seg_kinds: list[str] = []
    cursor = start_date
    while cursor <= end_date:
        chunk_end = min(end_date, cursor + timedelta(days=27))
        try:
            q = query_weather(
                conn,
                location=location,
                start_date=cursor.isoformat(),
                end_date=chunk_end.isoformat(),
                force=force,
            )
            for d in q.get("days") or []:
                merged_days[str(d.get("date"))] = d
            if q.get("location"):
                loc_info = q["location"]
            src = q.get("source") or {}
            if src.get("status"):
                seg_statuses.append(str(src.get("status")))
                if src.get("message"):
                    seg_msgs.append(str(src.get("message"))[:80])
            if q.get("data_kind"):
                seg_kinds.append(str(q.get("data_kind")))
        except Exception as exc:  # noqa: BLE001
            seg_statuses.append("offline")
            seg_msgs.append(str(exc)[:80])
        cursor = chunk_end + timedelta(days=1)
    merged_list = [merged_days[k] for k in sorted(merged_days.keys())]
    if seg_statuses and all(s in ("live", "cached") for s in seg_statuses):
        agg_status = "live" if "live" in seg_statuses else "cached"
    elif seg_statuses:
        agg_status = "degraded"
    else:
        agg_status = "offline"
    return {
        "location": loc_info,
        "days": merged_list,
        "data_kind": _pick_kind(merged_list),
        "source": {
            "name": "Open-Meteo",
            "status": agg_status,
            "message": "；".join(dict.fromkeys(seg_msgs))[:220],
            "segments": seg_kinds[:8],
        },
    }


def compute_business_weather(
    conn: Any,
    *,
    version: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """自动抓取工厂地点天气并计算 SKU×周的天气因子修正，写入天气调整台账与 factor_contributions。"""
    ensure_tables(conn)
    ensure_weather_factor_pool(conn)
    ver, weeks, as_of = _active_version_and_weeks(conn, version)
    if not weeks:
        return {"version": ver, "as_of_date": as_of, "weeks": [], "sku_count": 0, "total_delta_qty": 0.0, "source_status": "unavailable"}

    factories = _factory_rows(conn, "all")
    # SQLite 连接不能跨线程写缓存；此处按工厂顺序抓取，每个工厂按 28 天分片查询（query_weather 单次最多 31 天），
    # 历史/实时预报/远期气候参考三段自动路由，并优先命中缓存。
    range_start = datetime.strptime(weeks[0], "%Y-%m-%d").date()
    range_end = datetime.strptime(weeks[-1], "%Y-%m-%d").date() + timedelta(days=6)
    factory_weather: dict[str, dict[str, Any]] = {}
    for fac in factories:
        loc_raw = str(fac.get("location") or fac.get("factory_name") or "东莞市")
        factory_weather[str(fac["factory_code"])] = _query_weather_chunked(
            conn,
            location=loc_raw,
            start_date=range_start,
            end_date=range_end,
            force=force,
        )

    computed_at = _fmt_dt()
    # 先清理当前版本旧调整与对应因子贡献（仅清理本次涉及周）
    conn.execute("DELETE FROM weather_demand_adjustments WHERE version = ?", (ver,))
    if weeks:
        marks = ",".join("?" for _ in weeks)
        conn.execute(
            f"DELETE FROM factor_contributions WHERE factor_name = ? AND (COALESCE(version, '') = '' OR version = ?) AND week_start IN ({marks})",
            (WEATHER_FACTOR_NAME, ver, *weeks),
        )

    skus = [dict(r) for r in conn.execute("SELECT sku_id, sku_name, category, factory_code FROM skus WHERE status != '停产'").fetchall()]
    base_rows = conn.execute(
        "SELECT sku_id, week_start, baseline_qty FROM forecast_baseline WHERE version = ?",
        (ver,),
    ).fetchall()
    baseline_map: dict[tuple[str, str], float] = {
        (str(r["sku_id"]), str(r["week_start"])[:10]): float(r["baseline_qty"] or 0.0) for r in base_rows
    }

    total_delta = 0.0
    pos_delta = 0.0
    neg_delta = 0.0
    sku_touched: set[str] = set()
    source_statuses: set[str] = set()

    for sku in skus:
        sid = str(sku["sku_id"])
        fac_code = str(sku.get("factory_code") or "DG")
        cat = str(sku.get("category") or "")
        q = factory_weather.get(fac_code) or {}
        days = list(q.get("days") or [])
        src_status = str((q.get("source") or {}).get("status") or "offline")
        source_statuses.add(src_status)
        day_map = {str(d["date"]): d for d in days}
        for wk in weeks:
            wk_date = datetime.strptime(wk, "%Y-%m-%d").date()
            week_days = [day_map[(wk_date + timedelta(days=i)).isoformat()] for i in range(7) if (wk_date + timedelta(days=i)).isoformat() in day_map]
            if not week_days:
                continue
            feat = _week_features(week_days)
            # 离线季节估算不写入正式预测修正（仅保留 0 台账并明确标记）
            if feat["data_kind"] in ("fallback_climate", "unavailable", "mixed_fallback"):
                uplift, note = 0.0, "天气源离线或部分缺失，本期不写入正式天气修正（保持基线）"
            else:
                uplift, note = _compute_uplift(cat, tmax=feat["max_temp"], tmin=feat["min_temp"], precip_mm=feat["precip_mm"], rain_days=int(feat["rain_days"]))
            base_qty = baseline_map.get((sid, wk), 0.0)
            delta = round(base_qty * uplift / 100.0, 1)
            if uplift == 0.0:
                delta = 0.0
            conn.execute(
                """
                INSERT INTO weather_demand_adjustments
                (version, sku_id, week_start, factory_code, location, week_avg_temp, week_max_temp, week_min_temp,
                 precip_mm, rain_days, category, uplift_pct, delta_qty, rule_note, data_kind, source_status, computed_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(version, sku_id, week_start) DO UPDATE SET
                    factory_code=excluded.factory_code, location=excluded.location,
                    week_avg_temp=excluded.week_avg_temp, week_max_temp=excluded.week_max_temp,
                    week_min_temp=excluded.week_min_temp, precip_mm=excluded.precip_mm,
                    rain_days=excluded.rain_days, category=excluded.category,
                    uplift_pct=excluded.uplift_pct, delta_qty=excluded.delta_qty,
                    rule_note=excluded.rule_note, data_kind=excluded.data_kind,
                    source_status=excluded.source_status, computed_at=excluded.computed_at
                """,
                (
                    ver, sid, wk, fac_code, str((q.get("location") or {}).get("name") or ""),
                    feat["avg_temp"], feat["max_temp"], feat["min_temp"], feat["precip_mm"], int(feat["rain_days"]),
                    cat, uplift, delta, note, feat["data_kind"], feat["source_status"], computed_at,
                ),
            )
            if abs(delta) >= 1.0:
                conn.execute(
                    """
                    INSERT INTO factor_contributions
                    (version, week_start, sku_id, sku_name, factor_name, factor_type, delta_qty, direction, notes)
                    VALUES (?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        ver, wk, sid, str(sku.get("sku_name") or ""), WEATHER_FACTOR_NAME, WEATHER_FACTOR_TYPE,
                        delta, "正向" if delta > 0 else "负向",
                        f"系统自动天气因子｜{q.get('location', {}).get('display_name') or q.get('location', {}).get('name') or fac_code}｜{note}（数据：{feat['data_kind']}，{feat['source_status']}）",
                    ),
                )
                sku_touched.add(sid)
                total_delta += delta
                if delta > 0:
                    pos_delta += delta
                else:
                    neg_delta += delta

    # 写业务上下文缓存元数据，供 business-context 快速读取
    meta_payload = {
        "version": ver,
        "as_of_date": as_of,
        "weeks": weeks,
        "computed_at": computed_at,
        "total_delta_qty": round(total_delta, 1),
        "pos_delta_qty": round(pos_delta, 1),
        "neg_delta_qty": round(neg_delta, 1),
        "affected_sku_count": len(sku_touched),
        "source_status": "live" if source_statuses and source_statuses <= {"live", "cached"} else "degraded",
    }
    _cache_put(
        conn, f"biz_meta:{ver}", location_name="业务天气联动", latitude=None, longitude=None,
        timezone="Asia/Shanghai", start_date=weeks[0], end_date=weeks[-1], data_kind="business",
        source_status=meta_payload["source_status"], payload=meta_payload, ttl_seconds=6 * 3600,
    )
    return meta_payload


def prefetch_business_weather_caches(conn: Any, *, force: bool = False) -> dict[str, Any]:
    """后台预抓取：仅把工厂关联地点各时间段天气写入缓存（可配合 SQLite autocommit，避免网络请求期间长时间占写锁）。"""
    ensure_tables(conn)
    ver, weeks, _as_of = _active_version_and_weeks(conn)
    if not weeks:
        return {"prefetched": False, "chunks": 0}
    factories = _factory_rows(conn, "all")
    range_start = datetime.strptime(weeks[0], "%Y-%m-%d").date()
    range_end = datetime.strptime(weeks[-1], "%Y-%m-%d").date() + timedelta(days=6)
    chunks = 0
    errors: list[str] = []
    for fac in factories:
        loc_raw = str(fac.get("location") or fac.get("factory_name") or "东莞市")
        cursor = range_start
        while cursor <= range_end:
            chunk_end = min(range_end, cursor + timedelta(days=27))
            try:
                query_weather(
                    conn,
                    location=loc_raw,
                    start_date=cursor.isoformat(),
                    end_date=chunk_end.isoformat(),
                    force=force,
                )
                chunks += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{loc_raw}:{type(exc).__name__}")
            cursor = chunk_end + timedelta(days=1)
    return {"prefetched": True, "version": ver, "chunks": chunks, "errors": errors[:5]}


def apply_weather_to_forecast(conn: Any, *, version: str | None = None, weeks: list[str] | None = None, force: bool = False) -> dict[str, Any]:
    """需求预测流水线入口：先按最新天气重算并写入因子贡献层。"""
    meta = compute_business_weather(conn, version=version, force=force)
    return {
        "applied": bool(meta.get("weeks")),
        "factor_name": WEATHER_FACTOR_NAME,
        "version": meta.get("version"),
        "weeks": meta.get("weeks") or [],
        "affected_sku_count": meta.get("affected_sku_count", 0),
        "total_delta_qty": meta.get("total_delta_qty", 0.0),
        "pos_delta_qty": meta.get("pos_delta_qty", 0.0),
        "neg_delta_qty": meta.get("neg_delta_qty", 0.0),
        "source_status": meta.get("source_status", "offline"),
        "computed_at": meta.get("computed_at", ""),
    }


def get_business_context(conn: Any, *, factory: str = "all", force: bool = False) -> dict[str, Any]:
    """前端天气抽屉「自动业务联动」区：返回工厂位置天气、周度影响、SKU 明细与排产分析说明。"""
    ensure_tables(conn)
    ensure_weather_factor_pool(conn)
    ver, weeks, as_of = _active_version_and_weeks(conn)
    meta_row, meta_expired = _cache_get(conn, f"biz_meta:{ver}")
    adj_count_row = conn.execute(
        "SELECT COUNT(*) AS c FROM weather_demand_adjustments WHERE version = ?",
        (ver,),
    ).fetchone()
    adj_count = int(adj_count_row["c"]) if adj_count_row else 0
    # v14.18 P0: GET /weather/business-context 严格只读，绝不在打开抽屉时静默写入 weather_demand_adjustments
    if force:
        compute_business_weather(conn, version=ver, force=True)
        meta_row, _ = _cache_get(conn, f"biz_meta:{ver}")
        try:
            from backend.app.db.connection import append_audit
            append_audit(
                conn,
                "weather_apply",
                "weather_demand_adjustments",
                ver,
                f"人工确认刷新并应用天气需求修正（version={ver}, factory={factory}）",
            )
        except Exception as _exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("weather audit append skipped: %s", _exc)
    meta = dict((meta_row or {}).get("payload") or {})
    active_weeks = list(meta.get("weeks") or weeks)

    fac_rows = _factory_rows(conn, factory)
    fac_codes = [str(r["factory_code"]) for r in fac_rows]
    factories_out: list[dict[str, Any]] = []
    for fac in fac_rows:
        fac_code = str(fac["factory_code"])
        wk_start_date = datetime.strptime(active_weeks[0], "%Y-%m-%d").date() if active_weeks else _today_cst()
        wk_end_date = (
            datetime.strptime(active_weeks[-1], "%Y-%m-%d").date() + timedelta(days=6)
            if active_weeks
            else _today_cst()
        )
        q = _query_weather_chunked(
            conn,
            location=str(fac.get("location") or fac.get("factory_name") or "东莞市"),
            start_date=wk_start_date,
            end_date=wk_end_date,
            force=force,
        )
        # 聚合本工厂每日到周
        day_map = {str(d["date"]): d for d in q.get("days") or []}
        weekly: list[dict[str, Any]] = []
        for wk in active_weeks:
            wk_date = datetime.strptime(wk, "%Y-%m-%d").date()
            wdays = [day_map[(wk_date + timedelta(days=i)).isoformat()] for i in range(7) if (wk_date + timedelta(days=i)).isoformat() in day_map]
            feat = _week_features(wdays)
            # 工厂侧各品类规则与影响量
            cat_rows = conn.execute(
                """
                SELECT category, AVG(uplift_pct) AS uplift_pct, SUM(delta_qty) AS delta_qty, COUNT(*) AS n
                FROM weather_demand_adjustments
                WHERE version = ? AND factory_code = ? AND week_start = ?
                GROUP BY category ORDER BY category
                """,
                (ver, fac_code, wk),
            ).fetchall()
            cat_impacts = [
                {
                    "category": str(r["category"]),
                    "uplift_pct": round(float(r["uplift_pct"] or 0.0), 2),
                    "delta_qty": round(float(r["delta_qty"] or 0.0), 1),
                }
                for r in cat_rows
            ]
            weekly.append(
                {
                    "week_start": wk,
                    "week_end": (wk_date + timedelta(days=6)).isoformat(),
                    "avg_temp": feat["avg_temp"],
                    "max_temp": feat["max_temp"],
                    "min_temp": feat["min_temp"],
                    "precip_mm": feat["precip_mm"],
                    "rain_days": feat["rain_days"],
                    "data_kind": feat["data_kind"],
                    "source_status": feat["source_status"],
                    "category_impacts": cat_impacts,
                    "delta_qty": round(sum(c["delta_qty"] for c in cat_impacts), 1),
                }
            )
        factories_out.append(
            {
                "factory_code": fac_code,
                "factory_name": str(fac.get("factory_name") or fac_code),
                "location": q.get("location", {}).get("display_name") or q.get("location", {}).get("name") or fac.get("location"),
                "latitude": q.get("location", {}).get("latitude"),
                "longitude": q.get("location", {}).get("longitude"),
                "source_status": (q.get("source") or {}).get("status"),
                "source_message": (q.get("source") or {}).get("message"),
                "data_kind": q.get("data_kind"),
                "data_kind_label": q.get("data_kind_label"),
                "weekly": weekly,
            }
        )

    # SKU 影响明细（按工厂过滤）
    params: list[Any] = [ver]
    fac_clause = ""
    if factory and str(factory).lower() != "all":
        fac_clause = " AND a.factory_code = ?"
        params.append(str(factory).upper())
    adj_rows = conn.execute(
        f"""
        SELECT a.*, s.sku_name
        FROM weather_demand_adjustments a
        LEFT JOIN skus s ON s.sku_id = a.sku_id
        WHERE a.version = ?{fac_clause}
        ORDER BY ABS(a.delta_qty) DESC, a.week_start, a.sku_id
        """,
        params,
    ).fetchall()
    top_impacts = [
        {
            "sku_id": str(r["sku_id"]),
            "sku_name": str(r["sku_name"] or ""),
            "category": str(r["category"]),
            "factory_code": str(r["factory_code"]),
            "week_start": str(r["week_start"]),
            "location": str(r["location"]),
            "uplift_pct": round(float(r["uplift_pct"] or 0.0), 2),
            "delta_qty": round(float(r["delta_qty"] or 0.0), 1),
            "avg_temp": _round(r["week_avg_temp"], 1),
            "max_temp": _round(r["week_max_temp"], 1),
            "min_temp": _round(r["week_min_temp"], 1),
            "precip_mm": _round(r["precip_mm"], 1),
            "data_kind": str(r["data_kind"] or ""),
            "source_status": str(r["source_status"] or ""),
            "rule_note": str(r["rule_note"] or ""),
        }
        for r in adj_rows
        if abs(float(r["delta_qty"] or 0.0)) >= 1.0
    ][:12]

    # 品类层面聚合
    cat_agg: dict[str, dict[str, Any]] = {}
    for r in adj_rows:
        cat = str(r["category"])
        item = cat_agg.setdefault(cat, {"category": cat, "delta_qty": 0.0, "weeks": set(), "uplift_sum": 0.0, "n": 0})
        item["delta_qty"] += float(r["delta_qty"] or 0.0)
        item["weeks"].add(str(r["week_start"]))
        item["uplift_sum"] += float(r["uplift_pct"] or 0.0)
        item["n"] += 1
    category_impacts = [
        {
            "category": v["category"],
            "delta_qty": round(v["delta_qty"], 1),
            "avg_uplift_pct": round(v["uplift_sum"] / max(1, v["n"]), 2),
            "weeks": len(v["weeks"]),
        }
        for v in cat_agg.values()
        if abs(v["delta_qty"]) >= 0.5
    ]
    category_impacts.sort(key=lambda x: -abs(x["delta_qty"]))

    total_delta = round(sum(float(r["delta_qty"] or 0.0) for r in adj_rows), 1)
    pos_delta = round(sum(float(r["delta_qty"] or 0.0) for r in adj_rows if float(r["delta_qty"] or 0.0) > 0), 1)
    neg_delta = round(sum(float(r["delta_qty"] or 0.0) for r in adj_rows if float(r["delta_qty"] or 0.0) < 0), 1)
    total_base = 0.0
    if adj_rows:
        wk_set = sorted({str(r["week_start"]) for r in adj_rows})
        placeholders = ",".join("?" for _ in wk_set)
        base_params: list[Any] = [ver, *wk_set]
        base_fac_clause = ""
        if factory and str(factory).lower() != "all":
            base_fac_clause = " AND s.factory_code = ?"
            base_params.append(str(factory).upper())
        base_q = conn.execute(
            f"SELECT COALESCE(SUM(b.baseline_qty),0) AS q FROM forecast_baseline b JOIN skus s ON s.sku_id = b.sku_id WHERE b.version = ? AND b.week_start IN ({placeholders}){base_fac_clause}",
            base_params,
        ).fetchone()
        total_base = float(base_q["q"] or 0.0) if base_q else 0.0

    # 排产分析说明（不阻塞 APS，仅基于已有天气调整台账给出业务语言说明）
    aps_notes: list[str] = []
    if category_impacts:
        top = category_impacts[0]
        aps_notes.append(
            f"天气因子已写入正式需求预测：{top['category']}未来 {len(active_weeks)} 周合计 {top['delta_qty']:+.0f} 箱（平均 {top['avg_uplift_pct']:+.1f}%），APS 净需求与产能负荷已按修正后共识需求核算。"
        )
    else:
        aps_notes.append("当前未来窗口天气处于舒适区间或数据源离线，天气因子对正式需求修正为 0 箱；APS 排产保持原基线口径。")
    cold_weeks = [w for f in factories_out for w in f["weekly"] if float(w.get("min_temp") or 99) <= 8.0]
    hot_weeks = [w for f in factories_out for w in f["weekly"] if float(w.get("max_temp") or 0) >= 28.0]
    rainy_weeks = [w for f in factories_out for w in f["weekly"] if int(w.get("rain_days") or 0) >= 2]
    if cold_weeks:
        aps_notes.append(f"关注低温周：{cold_weeks[0]['week_start']} 起最低温 {cold_weeks[0]['min_temp']:.0f}°C，饮料需求承压，建议排产避免集中压库、优先核对冷链发运。")
    if hot_weeks:
        aps_notes.append(f"关注高温周：{hot_weeks[0]['week_start']} 起最高温 {hot_weeks[0]['max_temp']:.0f}°C，饮料/冲调备货可提前锁定，产线负荷需预留加班窗口。")
    if rainy_weeks:
        aps_notes.append(f"关注强降水周：{rainy_weeks[0]['week_start']} 起 ≥10mm 降雨 {rainy_weeks[0]['rain_days']} 天，礼盒/糕点线下动销与发运效率可能受扰。")

    statuses = [str((f.get("source_status") or "")) for f in factories_out]
    if not statuses or all(s == "offline" for s in statuses):
        overall_status = "offline"
    elif any(s == "degraded" for s in statuses):
        overall_status = "degraded"
    elif any(s == "cached" for s in statuses):
        overall_status = "cached"
    else:
        overall_status = "live"

    return {
        "version": ver,
        "as_of_date": as_of,
        "factory_scope": factory or "all",
        "factor_name": WEATHER_FACTOR_NAME,
        "factor_whitelisted": True,
        "source": {
            "name": "Open-Meteo",
            "status": overall_status,
            "message": "；".join(dict.fromkeys(f.get("source_message") or "" for f in factories_out if f.get("source_message"))),
            "updated_at": meta.get("computed_at") or _fmt_dt(),
        },
        "factories": factories_out,
        "weeks": active_weeks,
        "category_impacts": category_impacts,
        "top_sku_impacts": top_impacts,
        "totals": {
            "total_delta_qty": total_delta,
            "pos_delta_qty": pos_delta,
            "neg_delta_qty": neg_delta,
            "net_pct": round(total_delta / total_base * 100.0, 2) if total_base > 0 else 0.0,
            "affected_sku_count": int(meta.get("affected_sku_count") or 0),
        },
        "aps_analysis": {"notes": aps_notes},
        "computed_at": meta.get("computed_at") or _fmt_dt(),
        "cached": bool(meta_row is not None and not meta_expired and not force),
    }


def get_aps_weather_analysis(
    conn: Any,
    *,
    factory: str | None = None,
    start_date: str = "",
    horizon_days: int = 14,
) -> dict[str, Any]:
    """APS 概览附带的天气风险摘要（纯读缓存，不触发外部请求）。"""
    try:
        ensure_tables(conn)
        ent = conn.execute("SELECT active_version FROM enterprise_config WHERE id = 1").fetchone()
        ver = str(ent["active_version"]) if ent is not None else ""
        start_d = _parse_date(start_date, _today_cst())
        end_d = start_d + timedelta(days=max(1, int(horizon_days or 14)) - 1)
        weeks: list[str] = []
        cursor = start_d - timedelta(days=start_d.weekday())
        while cursor <= end_d:
            weeks.append(cursor.isoformat())
            cursor += timedelta(days=7)
        if not weeks:
            return {"available": False, "notes": [], "source_status": "unavailable"}
        fac_clause = ""
        params: list[Any] = [ver]
        if factory and str(factory).lower() != "all":
            fac_clause = " AND factory_code = ?"
            params.append(str(factory).upper())
        marks = ",".join("?" for _ in weeks)
        rows = conn.execute(
            f"""
            SELECT category, SUM(delta_qty) AS delta_qty, AVG(uplift_pct) AS uplift_pct,
                   AVG(week_max_temp) AS max_temp, MIN(week_min_temp) AS min_temp, SUM(precip_mm) AS precip_mm,
                   SUM(rain_days) AS rain_days, MAX(data_kind) AS data_kind
            FROM weather_demand_adjustments
            WHERE version = ?{fac_clause} AND week_start IN ({marks})
            GROUP BY category
            """,
            (*params, *weeks),
        ).fetchall()
        if not rows:
            return {"available": False, "version": ver, "weeks": weeks, "source_status": "unavailable", "notes": [], "category_impacts": []}
        impacts = [
            {
                "category": str(r["category"]),
                "delta_qty": round(float(r["delta_qty"] or 0.0), 1),
                "uplift_pct": round(float(r["uplift_pct"] or 0.0), 2),
                "max_temp": _round(r["max_temp"], 1),
                "min_temp": _round(r["min_temp"], 1),
                "precip_mm": _round(r["precip_mm"], 1),
                "rain_days": int(r["rain_days"] or 0),
                "data_kind": str(r["data_kind"] or ""),
            }
            for r in rows
            if abs(float(r["delta_qty"] or 0.0)) >= 1.0
        ]
        impacts.sort(key=lambda x: -abs(x["delta_qty"]))
        total = round(sum(x["delta_qty"] for x in impacts), 1)
        notes = []
        if impacts:
            top = impacts[0]
            notes.append(f"天气因子已计入 APS 需求口径：{top['category']}未来两周需求修正 {top['delta_qty']:+.0f} 箱（{top['uplift_pct']:+.1f}%），净需求与产能负荷按修正后结果计算。")
        min_temp = min((float(r["min_temp"] or 99) for r in rows), default=99)
        max_temp = max((float(r["max_temp"] or 0) for r in rows), default=0)
        rain_days = max((int(r["rain_days"] or 0) for r in rows), default=0)
        if min_temp <= 8.0:
            notes.append(f"低温风险：窗口内最低温 {min_temp:.0f}°C，饮料动销承压，建议控制成品库存与冷链发运节奏。")
        if max_temp >= 28.0:
            notes.append(f"高温机会：窗口内最高温 {max_temp:.0f}°C，饮料/冲调需求上修，需关注瓶颈线加班与备料。")
        if rain_days >= 2:
            notes.append(f"降水扰动：窗口内 ≥10mm 降雨 {rain_days} 天，礼赠/烘焙线下动销与配送效率可能下降。")
        return {
            "available": bool(impacts),
            "version": ver,
            "weeks": weeks,
            "source_status": "live",
            "total_delta_qty": total,
            "category_impacts": impacts,
            "notes": notes,
        }
    except Exception:
        return {"available": False, "notes": [], "source_status": "unavailable"}


def weather_preset_for_sandbox(conn: Any, *, location: str, start_date: str, end_date: str, force: bool = False) -> dict[str, Any]:
    """根据查询到的天气生成事件篮子条目（含原始输入、来源引用、结构化解析结果）。"""
    q = query_weather(conn, location=location, start_date=start_date, end_date=end_date, force=force)
    s = q.get("summary") or {}
    loc_disp = (q.get("location") or {}).get("display_name") or (q.get("location") or {}).get("name") or location
    kind_label = q.get("data_kind_label") or q.get("data_kind") or ""
    raw_input = (
        f"天气信号｜{loc_disp} {q.get('start_date')} ~ {q.get('end_date')}："
        f"平均气温 {s.get('avg_temp', 0):.1f}°C（最高 {s.get('avg_max', 0):.1f}°C / 最低 {s.get('avg_min', 0):.1f}°C），"
        f"累计降水 {s.get('total_precip', 0):.1f}mm（≥10mm 降雨 {s.get('rain_days', 0)} 天），"
        f"数据性质：{kind_label}（来源：Open-Meteo）"
    )
    tmax, tmin = float(s.get("avg_max") or 0.0), float(s.get("avg_min") or 0.0)
    precip, rain_days = float(s.get("total_precip") or 0.0), int(s.get("rain_days") or 0)
    effects: list[tuple[str, float, str]] = []
    for cat in ("饮料", "冲调", "礼盒", "糕点", "糖果", "零食"):
        up, note = _compute_uplift(cat, tmax=tmax, tmin=tmin, precip_mm=precip, rain_days=rain_days)
        if abs(up) > 0.05:
            effects.append((cat, up, note))
    effects.sort(key=lambda x: -abs(x[1]))
    warnings: list[str] = []
    if effects:
        cat, up, note = effects[0]
        params = {
            "factor_type": "weather",
            "scope_type": "category",
            "categories": [cat],
            "pct": round(up, 1),
            "weeks_count": min(4, max(1, (datetime.strptime(q.get("end_date"), "%Y-%m-%d").date() - datetime.strptime(q.get("start_date"), "%Y-%m-%d").date()).days // 7 + 1)),
            "location": loc_disp,
            "start_date": q.get("start_date"),
            "end_date": q.get("end_date"),
            "data_kind": q.get("data_kind"),
        }
        factor_label = f"{cat}需求 {up:+.1f}%（天气驱动）"
        summary = f"{cat} · {params['weeks_count']} 周 · {up:+.1f}% · {loc_disp}"
        basis = f"天气规则：{note}（{s.get('avg_temp', 0):.1f}°C / 降水 {precip:.1f}mm）"
        if len(effects) > 1:
            others = "；".join(f"{c} {u:+.1f}%" for c, u, _ in effects[1:3])
            warnings.append(f"同时触发其他品类影响：{others}，可在编辑中改为全盘或调整品类")
    else:
        params = {
            "factor_type": "weather",
            "scope_type": "category",
            "categories": ["饮料"],
            "pct": 0.0,
            "weeks_count": 1,
            "location": loc_disp,
            "start_date": q.get("start_date"),
            "end_date": q.get("end_date"),
            "data_kind": q.get("data_kind"),
        }
        factor_label = "天气冲击中性（0.0%）"
        summary = f"天气处于舒适区间，未触发品类敏感阈值 · {loc_disp}"
        basis = f"天气规则：平均 {s.get('avg_temp', 0):.1f}°C、降水 {precip:.1f}mm，未达到饮料/冲调/烘焙敏感阈值；可手动设定幅度做压力测试"
        warnings.append("当前天气未触发自动阈值，带入后影响为 0%，可编辑幅度后再推演")
    if q.get("data_kind") in ("fallback_climate", "mixed_fallback") or q.get("data_kind") == "unavailable":
        warnings.append("该日期为离线季节估算数据，仅作参考，不代表真实逐日预报")
    return {
        "raw_input": raw_input,
        "source_type": "weather",
        "source_ref": {
            "location": loc_disp,
            "latitude": (q.get("location") or {}).get("latitude"),
            "longitude": (q.get("location") or {}).get("longitude"),
            "start_date": q.get("start_date"),
            "end_date": q.get("end_date"),
            "data_kind": q.get("data_kind"),
            "data_kind_label": kind_label,
            "source_name": "Open-Meteo",
            "source_status": (q.get("source") or {}).get("status"),
            "source_url": "https://open-meteo.com/",
        },
        "preset": {
            "factor_type": "weather",
            "factor_label": factor_label,
            "summary": summary,
            "params": params,
            "interpretation_basis": basis,
            "confidence": 0.78 if q.get("data_kind") not in ("fallback_climate", "mixed_fallback") else 0.4,
            "warnings": warnings,
        },
    }


