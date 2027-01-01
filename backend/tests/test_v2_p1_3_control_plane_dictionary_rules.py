"""P1-3 守卫：PG 控制面、业务数据字典（GS-07）、AI 经验规则（GS-06）服务单测。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from backend.app.db import warehouse_client
from backend.app.services import (
    v2_business_dictionary as dict_svc,
    v2_control_plane as cp_svc,
    v2_experience_rules as rule_svc,
)

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "backend" / "tests" / "v2_golden" / "fixtures"


@pytest.fixture(autouse=True)
def _local_mode(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SCM_DATA_SOURCE", "local")
    warehouse_client.reset_warehouse_client_cache()
    yield
    warehouse_client.reset_warehouse_client_cache()


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    try:
        yield c
    finally:
        c.close()


def test_control_plane_versions_seed_effective_dates_and_activate(conn) -> None:
    rows = json.loads((FIX / "pg_cfg_control_plane_versions.json").read_text(encoding="utf-8"))
    assert cp_svc.seed_control_plane_rows(conn, rows) == 4
    lines = cp_svc.get_lines(conn, "T_GD01", effective_on="2027-01-04")
    assert [x["line_code"] for x in lines] == ["LN-01", "LN-02", "LN-03"]
    assert cp_svc.get_constraints_5m1e(conn, "T_GD01", effective_on="2027-01-04")["oee_factor"]["LN-02"] == 0.8
    assert cp_svc.get_shifts_calendar(conn, "T_GD01", effective_on="2027-01-04")["maintenance_windows"][0]["line_code"] == "LN-02"

    pm = cp_svc.get_planning_mode(conn, "T_GD01", item_code="FG-MTS-02", effective_on="2027-01-04")
    assert pm["plan_mode"] == "MTS" and pm["forecast_weight"] == 1
    assert cp_svc.get_planning_mode(conn, "T_GD01", item_code="FG-MTO-01")["plan_mode"] == "MTO"
    assert cp_svc.get_planning_mode(conn, "T_GD01", item_code="FG-MTO-01")["forecast_weight"] == 0

    # GS-02: PLANNING_MODE v2 切 FG-MTS-02 -> MTO，生效日 2027-01-04，旧版本自动归档
    v2 = cp_svc.create_control_plane_version(
        conn,
        "T_GD01",
        "PLANNING_MODE",
        {
            "default_plan_mode": "MTS",
            "sku_overrides": {"FG-MTO-01": "MTO", "FG-MTO-02": "MTO", "FG-MTS-02": "MTO"},
        },
        version_no=2,
        effective_from="2027-01-04",
        status="ACTIVE",
        created_by="planner",
    )
    assert v2["version_no"] == 2 and v2["status"] == "ACTIVE"
    v1 = cp_svc.get_control_plane_version(conn, "T_GD01", "PLANNING_MODE", 1)
    assert v1["status"] == "ARCHIVED"
    new_pm = cp_svc.get_planning_mode(conn, "T_GD01", item_code="FG-MTS-02", effective_on="2027-01-04")
    assert new_pm["plan_mode"] == "MTO" and new_pm["forecast_weight"] == 0 and new_pm["version_no"] == 2
    # 生效前历史日期仍读到 v1 MTS（版本化生效日严格生效）
    old_pm = cp_svc.get_planning_mode(conn, "T_GD01", item_code="FG-MTS-02", effective_on="2027-01-03")
    assert old_pm["version_no"] is None or old_pm["plan_mode"] == "MTS"

    draft = cp_svc.create_control_plane_version(
        conn, "T_GD01", "PLANNING_MODE", {"default_plan_mode": "MTS"}, version_no=3, effective_from="2027-02-01"
    )
    assert draft["status"] == "DRAFT"
    activated = cp_svc.activate_control_plane_version(conn, "T_GD01", "PLANNING_MODE", 3, approved_by="boss")
    assert activated["status"] == "ACTIVE" and activated["approved_by"] == "boss"
    assert cp_svc.get_control_plane_version(conn, "T_GD01", "PLANNING_MODE", 2)["status"] == "ARCHIVED"
    with pytest.raises(cp_svc.ControlPlaneError):
        cp_svc.create_control_plane_version(conn, "T_GD01", "BAD_DOMAIN", {})


def test_business_dictionary_seed_and_gs07_preview_does_not_mutate_active(conn) -> None:
    rows = json.loads((FIX / "pg_cfg_business_dictionary.json").read_text(encoding="utf-8"))
    assert dict_svc.seed_dictionary_rows(conn, rows) == 6
    active = dict_svc.get_active_dictionary_term(conn, "T_GD01", "otif_rate", effective_on="2027-01-03")
    assert active["version_no"] == 1 and active["status"] == "ACTIVE"
    assert active["formula_expression"] == "SUM(on_time_qty) / SUM(shipped_qty)"
    v2 = dict_svc.get_dictionary_term_version(conn, "T_GD01", "otif_rate", 2)
    assert v2["status"] == "DRAFT"
    assert len(dict_svc.list_dictionary_terms(conn, "T_GD01")) == 6
    assert dict_svc.get_active_dictionary_term(conn, "T_GD01", "profit_amount_nullable")["formula_expression"] is None

    preview = dict_svc.preview_formula_version_30d(
        conn,
        "T_GD01",
        "otif_rate",
        "AVG_over_item(SUM(on_time_qty) / SUM(shipped_qty))",
        date_to="2027-01-03",
        days=30,
        persist=False,
    )
    assert preview["old_value"] == 0.9
    assert preview["new_value"] == 0.875
    assert preview["delta"] == -0.025 and preview["delta_pp"] == -2.5
    assert preview["by_item"] == {
        "FG-MTS-01": 0.9,
        "FG-MTS-02": 0.8,
        "FG-MTS-03": 1.0,
        "FG-MTS-04": 0.8,
    }
    assert preview["window_start"] == "2026-12-05" and preview["window_end"] == "2027-01-03"
    # 草稿不生效：ACTIVE 仍为 v1，悬停字典仅返回生效版本
    assert dict_svc.get_active_dictionary_term(conn, "T_GD01", "otif_rate")["version_no"] == 1
    display = {r["term_code"]: r for r in dict_svc.get_effective_dictionary_for_display(conn, "T_GD01")}
    assert display["otif_rate"]["version_no"] == 1 and display["otif_rate"]["version_no"] != 2

    # 新建 v2 草稿并自动存 30 天预览；历史快照值严格不变
    res = dict_svc.create_dictionary_draft_with_preview(
        conn,
        "T_GD01",
        "otif_rate",
        "订单满足率",
        "按物料等权看近 30 天准时足量交付比例",
        "AVG_over_item(SUM(on_time_qty) / SUM(shipped_qty))",
        effective_from="2027-01-04",
        updated_by="planner",
    )
    # 已存在 v2 草稿，自动递增为 v3 草稿
    assert res["draft"]["version_no"] == 3 and res["draft"]["status"] == "DRAFT"
    assert res["preview"]["delta"] == -0.025
    assert res["draft"]["preview_30d_impact_json"]["new_value"] == 0.875
    assert dict_svc.get_active_dictionary_term(conn, "T_GD01", "otif_rate")["version_no"] == 1

    activated = dict_svc.activate_dictionary_version(conn, "T_GD01", "otif_rate", 2, actor="boss")
    assert activated["status"] == "ACTIVE"
    assert dict_svc.get_active_dictionary_term(conn, "T_GD01", "otif_rate")["version_no"] == 2
    assert dict_svc.get_dictionary_term_version(conn, "T_GD01", "otif_rate", 1)["status"] == "ARCHIVED"


def test_experience_rules_default_soft_hard_escalation_and_conflict_check(conn) -> None:
    rows = json.loads((FIX / "pg_ai_experience_rules.json").read_text(encoding="utf-8"))
    assert rule_svc.seed_experience_rule_rows(conn, rows) == 2
    hard = rule_svc.get_experience_rule(conn, "T_GD01", "EXP-GS06-R01")
    soft = rule_svc.get_experience_rule(conn, "T_GD01", "EXP-DEFAULT-SOFT-01")
    assert hard["constraint_strength"] == "HARD" and "人工显式升格 HARD 特例" in hard["title_zh"]
    assert hard["compiled_dsl_json"]["type"] == "NO_DEFER_BY_CUSTOMER"
    assert soft["constraint_strength"] == "SOFT" and soft["priority_weight"] == 40
    assert soft["conflict_check_status"] == "PASSED"

    # ADR-04：默认口语编译必须是 SOFT；只有显式升格才 HARD
    compiled_soft = rule_svc.compile_experience_rule("A 客户的订单永远不能往后顺延，必须按期交货。")
    assert compiled_soft["constraint_strength"] == "SOFT" and compiled_soft["priority_weight"] == 50
    assert compiled_soft["compiled_dsl_json"]["type"] == "NO_DEFER_BY_CUSTOMER"
    compiled_hard = rule_svc.compile_experience_rule(
        "A 客户的订单永远不能往后顺延，必须按期交货。", explicit_hard_escalation=True
    )
    assert compiled_hard["constraint_strength"] == "HARD" and compiled_hard["priority_weight"] == 90
    assert compiled_hard["compiled_dsl_json"]["manual_escalation"] is True

    # 新建默认规则：默认 SOFT + 自动冲突预检 PASSED + 确认生效
    created = rule_svc.create_experience_rule(
        conn,
        "T_GD01",
        "EXP-NEW-SOFT-01",
        title_zh="优先按期交付",
        raw_nl_text="尽量优先保障客户订单按期交货",
        scope_json={"factory_code": "FAC01", "customer_codes": ["CUST-B-03"]},
        compiled_dsl_json={"type": "NO_DEFER_BY_CUSTOMER", "customer_code": "CUST-B-03", "max_delay_days": 0},
    )
    assert created["constraint_strength"] == "SOFT" and created["priority_weight"] == 50
    assert created["conflict_check_status"] == "PASSED"
    active = rule_svc.confirm_activate_rule(conn, "T_GD01", "EXP-NEW-SOFT-01", approved_by="boss")
    assert active["status"] == "ACTIVE" and active["approved_by"] == "boss"
    matched = rule_svc.get_active_rules_for_context(conn, "T_GD01", factory_code="FAC01", customer_code="CUST-B-03")
    assert matched[0]["rule_code"] == "EXP-NEW-SOFT-01"
    assert {r["rule_code"] for r in matched} == {"EXP-NEW-SOFT-01", "EXP-DEFAULT-SOFT-01"}
    assert rule_svc.increment_rule_hits(conn, "T_GD01", ["EXP-NEW-SOFT-01"]) == {"EXP-NEW-SOFT-01": 1}
    assert rule_svc.get_experience_rule(conn, "T_GD01", "EXP-NEW-SOFT-01")["hit_count"] == 1

    # 冲突检测：同客户禁止顺延 vs 允许顺延 -> CONFLICT 且禁止生效
    rule_svc.create_experience_rule(
        conn,
        "T_GD01",
        "EXP-CONFLICT-01",
        title_zh="允许B客户延期",
        raw_nl_text="B 客户订单可以延期 2 天",
        scope_json={"factory_code": "FAC01", "customer_codes": ["CUST-B-03"]},
        compiled_dsl_json={"type": "ALLOW_DEFER_BY_CUSTOMER", "customer_code": "CUST-B-03", "max_delay_days": 2},
    )
    res = rule_svc.check_rule_conflict(conn, "T_GD01", "EXP-CONFLICT-01", persist=True)
    assert res["status"] == "CONFLICT"
    assert rule_svc.get_experience_rule(conn, "T_GD01", "EXP-CONFLICT-01")["conflict_check_status"] == "CONFLICT"
    with pytest.raises(rule_svc.ExperienceRuleError, match="冲突预检未通过"):
        rule_svc.confirm_activate_rule(conn, "T_GD01", "EXP-CONFLICT-01")

    # GS-06 人工显式升格 HARD 特例可确认生效，且命中数 0->1
    confirmed = rule_svc.confirm_activate_rule(conn, "T_GD01", "EXP-GS06-R01", approved_by="boss")
    assert confirmed["status"] == "ACTIVE" and confirmed["hit_count"] == 0
    assert rule_svc.increment_rule_hits(conn, "T_GD01", ["EXP-GS06-R01"])["EXP-GS06-R01"] == 1
    hard_ctx = rule_svc.get_active_rules_for_context(conn, "T_GD01", factory_code="FAC01", customer_code="CUST-A-02")
    assert hard_ctx[0]["rule_code"] == "EXP-GS06-R01"
    assert hard_ctx[0]["constraint_strength"] == "HARD"
