"""Wave 3B (F9 / F10 / F13) permanent root-cause regression tests."""

from __future__ import annotations

import pytest

from backend.app.db.connection import db_session
from backend.app.services import aps, aps_closed_loop, fva_audit, snapshots


def test_f9_move_work_order_returns_fresh_overview_and_syncs_job() -> None:
    """F9: 改交期重排必须推进写版本并返回最新 overview 与 updated_job，且可撤销。"""
    with db_session() as conn:
        ov0 = aps.get_aps_overview(conn, factory="all", horizon_days=14, include_alternatives=False)
        day_labels = ov0.get("day_labels") or []
        items = (ov0.get("active_plan") or {}).get("items") or []
        flex = next((j for j in items if not j.get("is_frozen") and j.get("line_code")), None)
        assert flex is not None, "Expected at least one flexible work order"
        mo_id = str(flex["mo_id"])
        orig_due = str(flex["due_date"])
        target_due = next(
            (str(d["date"]) for d in day_labels[5:] if str(d["date"]) != orig_due),
            orig_due,
        )
        assert target_due != orig_due

        res = aps.move_work_order(
            conn,
            mo_id=mo_id,
            new_due_date=target_due,
            factory="all",
            horizon_days=14,
            actor="pytest",
        )
        try:
            assert res["due_date"] == target_due
            assert res["to_due_date"] == target_due
            assert res["overview"] is not None
            assert res["updated_job"] is not None
            assert str(res["updated_job"]["due_date"]) == target_due
            assert "on_time_rate" in (res.get("kpi_summary") or {})
        finally:
            if res.get("snapshot_id"):
                snapshots.rollback_snapshot(conn, snapshot_id=str(res["snapshot_id"]), actor="pytest")


def test_f10_overlap_ratio_truly_compresses_hours_and_reverts() -> None:
    """F10: 调大重叠比例后求解器真正压缩排程工时与完工时间，返回前后回执且可一键撤销。"""
    with db_session() as conn:
        ov0 = aps.get_aps_overview(conn, factory="all", horizon_days=14, include_alternatives=False)
        items = (ov0.get("active_plan") or {}).get("items") or []
        flex = next(
            (j for j in items if not j.get("is_frozen") and float(j.get("plan_hours") or 0) >= 3.0),
            None,
        )
        assert flex is not None, "Expected a flexible job with >= 3h duration"
        mo_id = str(flex["mo_id"])

        res = aps_closed_loop.update_wo_overlap_and_station(
            conn,
            mo_id=mo_id,
            overlap_ratio=0.5,
            station_slot=1,
            manual_override_note="pytest overlap F10",
            factory="all",
            actor="pytest",
        )
        try:
            assert res["overlap_ratio"] == pytest.approx(0.5, abs=0.01)
            assert res["saved_hours"] > 0.0
            assert res["after_hours"] < res["before_hours"]
            assert res["overview"] is not None
            after_job = next(
                (x for x in (res["overview"]["active_plan"]["items"] or []) if str(x["mo_id"]) == mo_id),
                None,
            )
            assert after_job is not None
            assert float(after_job["plan_hours"]) == pytest.approx(float(res["after_hours"]), abs=0.05)
        finally:
            aps_closed_loop.undo_last_aps_action(conn, factory="all", actor="pytest")


def test_f13_bias_correction_distinguishes_full_excess_and_damped_receipt() -> None:
    """F13: 偏差纠偏必须区分全量多备口径与阻尼纠偏量，且应用后返回前后 8 周总预测回执并可撤销。"""
    with db_session() as conn:
        pv = fva_audit.get_bias_correction_preview(conn, factory="all")
        assert "full_excess_cases_8w" in pv
        assert "full_excess_capital_yuan" in pv
        assert "cost_basis_note" in pv
        if pv["triggered"]:
            assert abs(float(pv["full_excess_cases_8w"])) > abs(float(pv["excess_cases_8w"]))
            assert abs(float(pv["full_excess_capital_yuan"])) > abs(float(pv["freed_capital_yuan"]))

            applied = fva_audit.apply_bias_correction(conn, factory="all", actor="pytest")
            try:
                assert applied["before_8w_total"] > 0
                assert applied["after_8w_total"] > 0
                assert applied["before_8w_total"] != applied["after_8w_total"]
            finally:
                fva_audit.revert_bias_correction(conn, factory="all", actor="pytest")
