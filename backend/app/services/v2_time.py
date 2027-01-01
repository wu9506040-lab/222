"""SCM v2 时间工具：业务默认日期统一使用 UTC+8 系统当前日期，禁止写死夹具日期。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

UTC8 = timezone(timedelta(hours=8))


def today_utc8_iso() -> str:
    """返回 UTC+8 当前日期（YYYY-MM-DD）。"""
    return datetime.now(UTC8).date().isoformat()
