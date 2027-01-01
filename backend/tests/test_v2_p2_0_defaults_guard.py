"""P2-0 守卫：清除经验规则/控制面路由中的示例工厂与客户生产默认值。"""
from __future__ import annotations

import re
from pathlib import Path

from backend.app.services import v2_experience_rules as rule_svc

ROOT = Path(__file__).resolve().parents[2]


def test_p2_0_no_hardcoded_demo_factory_or_customer_defaults() -> None:
    for rel in (
        "backend/app/services/v2_experience_rules.py",
        "backend/app/api/routers/v2_control_plane.py",
    ):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert "FAC01" not in src, f"{rel} 仍含示例工厂默认值 FAC01"
        assert "CUST-A-02" not in src, f"{rel} 仍含示例客户默认值 CUST-A-02"
    router_src = (ROOT / "backend/app/api/routers/v2_control_plane.py").read_text(encoding="utf-8")
    assert not re.search(r"factory_code\s*:\s*str\s*=\s*['\"]", router_src)
    assert not re.search(r"customer_code\s*:\s*str\s*=\s*['\"]", router_src)
    assert re.search(r"factory_code\s*:\s*str\s*\|\s*None\s*=\s*None", router_src)
    assert re.search(r"customer_code\s*:\s*str\s*\|\s*None\s*=\s*None", router_src)


def test_p2_0_compile_defaults_to_none_and_has_no_demo_scope() -> None:
    compiled = rule_svc.compile_experience_rule("A 客户订单必须按期交货")
    assert compiled["constraint_strength"] == "SOFT"
    assert "FAC01" not in str(compiled.get("scope_json"))
    assert "CUST-A-02" not in str(compiled.get("scope_json"))
    assert "customer_code" not in (compiled.get("compiled_dsl_json") or {})
    scoped = rule_svc.compile_experience_rule(
        "A 客户订单必须按期交货",
        factory_code="F_FACTORY_X",
        customer_code="C_CUSTOMER_X",
    )
    assert scoped["scope_json"]["factory_code"] == "F_FACTORY_X"
    assert scoped["scope_json"]["customer_codes"] == ["C_CUSTOMER_X"]
    assert scoped["compiled_dsl_json"]["customer_code"] == "C_CUSTOMER_X"
