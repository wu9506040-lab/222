"""向后兼容别名垫片：真实实现已迁至 backend.app.core.ledger（L2 core 层）。"""
from __future__ import annotations

import sys
from backend.app.core import ledger as _core_ledger

sys.modules[__name__] = _core_ledger
