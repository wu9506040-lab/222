"""向后兼容别名垫片：真实实现已迁至 backend.app.core.llm_client（L2 core 层）。"""
from __future__ import annotations

import sys
from backend.app.core import llm_client as _core_llm_client

sys.modules[__name__] = _core_llm_client
