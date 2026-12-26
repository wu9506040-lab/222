"""进程内轻量级依赖倒置回调注册表（DIP Hook Registry）。

用于消除 L3 services 内部的双向互引（例如 aps_pegging_svc -> aps、aps -> sandbox_engine、
forecasting -> fva_audit），让低层模块只依赖 L2 core.hooks，高层模块在导入时注册实现。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_HOOKS: dict[str, Callable[..., Any]] = {}


def register_hook(name: str, fn: Callable[..., Any]) -> None:
    """注册或覆盖指定名称的回调实现。"""
    _HOOKS[name] = fn


def get_hook(name: str) -> Callable[..., Any] | None:
    """读取已注册回调；未注册时返回 None。"""
    return _HOOKS.get(name)


def call_hook(name: str, *args: Any, **kwargs: Any) -> Any:
    """调用已注册回调；未注册时抛出清晰的 RuntimeError。"""
    fn = _HOOKS.get(name)
    if fn is None:
        raise RuntimeError(f"Service hook '{name}' is not registered yet")
    return fn(*args, **kwargs)
