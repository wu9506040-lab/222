"""V3.0 企业三速时钟防抖与实单冲减核心引擎（慢时钟策略防抖 + 中时钟实单冲减 + 快时钟冻结/熔断）。"""

from __future__ import annotations

import math
import sqlite3
from typing import Any

from backend.app.db.adapter import safe_execute_optional

DEFAULT_DEADBAND_PCT = 15.0
DEFAULT_FREEZE_DAYS = 3
DEFAULT_RECON_THRESHOLD_PCT = 0.5


def get_clock_policies(conn: sqlite3.Connection) -> dict[str, Any]:
    """统一从治理中心读取三速时钟与熔断参数（无记录时返回标准默认值）。"""
    deadband_pct = DEFAULT_DEADBAND_PCT
    freeze_days = DEFAULT_FREEZE_DAYS
    shadow_mode = False
    recon_breaker_enabled = True

    cur = safe_execute_optional(conn, "SELECT policy_key, value_num FROM gov_policies")
    if cur is not None:
        for r in cur.fetchall():
            k = str(r["policy_key"])
            v = r["value_num"]
            if v is None:
                continue
            if k == "safety_stock_deadband_pct":
                deadband_pct = max(0.0, min(50.0, float(v)))
            elif k == "aps_freeze_days":
                freeze_days = max(1, min(7, int(float(v))))

    fcur = safe_execute_optional(conn, "SELECT flag_key, is_enabled FROM gov_flags")
    if fcur is not None:
        for r in fcur.fetchall():
            k = str(r["flag_key"])
            if k == "shadow_mode":
                shadow_mode = bool(int(r["is_enabled"] or 0))
            elif k == "recon_breaker":
                recon_breaker_enabled = bool(int(r["is_enabled"] or 0))

    return {
        "slow_clock": {
            "safety_stock_deadband_pct": deadband_pct,
            "cadence": "月度/季度评审锁定",
        },
        "medium_clock": {
            "order_netting_formula": "GR_t = max(F_t, O_t)",
            "cadence": "周度 S&OP 锁版",
        },
        "fast_clock": {
            "aps_freeze_days": freeze_days,
            "shadow_mode": shadow_mode,
            "recon_breaker_enabled": recon_breaker_enabled,
            "recon_threshold_pct": DEFAULT_RECON_THRESHOLD_PCT,
            "cadence": "日/周滚动带锁排程",
        },
    }


# ============================================================================
# 1. 慢时钟（策略层）：15% 安全库存死区防抖
# ============================================================================


def evaluate_stock_replenishment_deadband(
    on_hand: float,
    safety_stock: float,
    *,
    deadband_pct: float = DEFAULT_DEADBAND_PCT,
) -> dict[str, Any]:
    """库存水位触发防抖判定：在安全库存 ±15% 死区内的微小波动不触发紧急补产重排报警。"""
    oh = float(on_hand)
    ss = max(0.0, float(safety_stock))
    if ss <= 0:
        return {
            "in_deadband": False,
            "trigger_replenish": oh <= 0,
            "deviation_pct": 0.0,
            "deadband_pct": float(deadband_pct),
            "lower_bound": 0.0,
            "upper_bound": 0.0,
            "reason": "未设置安全库存红线",
        }
    ratio = float(deadband_pct) / 100.0
    lower = round(ss * (1.0 - ratio), 1)
    upper = round(ss * (1.0 + ratio), 1)
    dev_pct = round((oh - ss) / ss * 100.0, 2)
    in_deadband = lower <= oh <= upper
    trigger_replenish = oh < lower
    if trigger_replenish:
        reason = f"库存 {oh:,.0f} 跌破安全线防抖下界 {lower:,.0f}（-{deadband_pct:g}%），触发补产/调拨预警"
    elif in_deadband:
        reason = f"库存 {oh:,.0f} 位于安全线 ±{deadband_pct:g}% 死区（{lower:,.0f}~{upper:,.0f}），静默防抖不触发重排"
    else:
        reason = f"库存 {oh:,.0f} 高于安全线防抖上界 {upper:,.0f}，水位安全"
    return {
        "in_deadband": in_deadband,
        "trigger_replenish": trigger_replenish,
        "deviation_pct": dev_pct,
        "deadband_pct": float(deadband_pct),
        "lower_bound": lower,
        "upper_bound": upper,
        "reason": reason,
    }


# ============================================================================
# 2. 中时钟（计划层）：实单冲减 GR_t = max(F_t, O_t) 与时间分桶净需求 / ERT 分配
# ============================================================================


def compute_gross_requirement(forecast_qty: float, actual_order_qty: float) -> dict[str, Any]:
    """标准实单冲减公式：GR_t = max(F_t, O_t)。"""
    f_val = max(0.0, round(float(forecast_qty), 2))
    o_val = max(0.0, round(float(actual_order_qty), 2))
    gr = round(max(f_val, o_val), 2)
    return {
        "forecast_qty": f_val,
        "actual_order_qty": o_val,
        "gross_requirement_qty": gr,
        "consumption_source": "actual_order" if o_val > f_val else "forecast",
    }


# ============================================================================
# 3. 快时钟（执行层）：冻结期硬拦截与 0.5% 账实差异熔断
# ============================================================================


