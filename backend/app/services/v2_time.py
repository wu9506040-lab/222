"""SCM v2 时间工具：业务默认日期统一使用 UTC+8 系统当前日期，禁止写死夹具日期。"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

UTC8 = timezone(timedelta(hours=8))
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def today_utc8_iso() -> str:
    """返回 UTC+8 当前日期（YYYY-MM-DD）。"""
    return datetime.now(UTC8).date().isoformat()


def validate_iso_date(value: str | None, field_name: str, *, allow_none: bool = True) -> str | None:
    """严格校验 YYYY-MM-DD 有效日期；拒绝时间戳、斜杠日期、越界日期等非法输入。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        if allow_none:
            return None
        raise ValueError(f"{field_name} 必须为 YYYY-MM-DD 格式日期，不能为空")
    raw = str(value).strip()
    if not _ISO_DATE_RE.fullmatch(raw):
        raise ValueError(f"{field_name} 必须为 YYYY-MM-DD 格式的有效日期，当前: {value!r}")
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{field_name} 不是有效日期: {value!r}") from exc
    if parsed.isoformat() != raw:
        raise ValueError(f"{field_name} 必须为 YYYY-MM-DD 格式的有效日期，当前: {value!r}")
    return raw
