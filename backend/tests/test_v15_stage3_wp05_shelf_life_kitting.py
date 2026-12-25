"""v15.1 Stage 3 / WP-05 验收测试：AC-10 / AC-11 运行时批次保质期、原料 FEFO、QMS 隔离全拦、零 ETA 冲突与 CP-SAT 效期软约束。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient
from backend.app.db import connection, security
from backend.app.main import app
from backend.app.services import inventory_truth


def _client() -> TestClient:
    return TestClient(app, headers={"X-Platform-Token": security.issue_session_token("U-ADMIN", "admin", "管理层")})


def test_ac10_kitting_truth_in_transit_qms_all_mos_eta_and_fefo():
    client = _client()
    r = client.get("/api/v1/inventory-truth/kitting?factory=all")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    summary = data["summary"]

    # 1. 在途足量覆盖的物料必须 effective_gap == 0 且标 '在途覆盖'
    for m in data["materials"]:
        if m["status"] == "在途覆盖":
            assert float(m["effective_gap"]) == 0.0
            assert float(m["raw_gap"]) > 0.0

    # 2. 严禁存在仍标齐套但有效开工日 < 缺料 ETA 的冲突工单
    assert summary["scheduled_kitted_eta_conflict_count"] == 0

    # 3. 原料 FEFO 领料严格按到期日升序分配，且跳过隔离与过期批次
    with connection.db_session() as conn:
        inv_m21 = inventory_truth.get_usable_inventory(conn, "M-021", "material")
        assert inv_m21["quarantined_qty"] >= 350.0
        exp_dates = [lot["expire_date"] for lot in inv_m21["usable_lots"]]
        assert exp_dates == sorted(exp_dates)

        # 验证所有消耗 M-021 的工单都被拦截（绝不只拦 1 张）
        expected_m21_mos = {
            str(row["mo_id"])
            for row in conn.execute(
                """
                SELECT DISTINCT w.mo_id
                FROM work_orders w
                JOIN bom_items b ON b.sku_id = w.sku_id
                WHERE b.material_id = 'M-021'
                """
            ).fetchall()
        }
        blocked_set = set(summary["qms_blocked_mos"])
        assert expected_m21_mos.issubset(blocked_set), f"Missing QMS blocked MOs: {expected_m21_mos - blocked_set}"

    # 4. API FEFO 接口验证
    rf = client.get("/api/v1/inventory-truth/fefo/M-021?required_qty=500")
    assert rf.status_code == 200, rf.text
    allocs = rf.json()["data"]["allocations"]
    if len(allocs) >= 2:
        assert allocs[0]["expire_date"] <= allocs[1]["expire_date"]


def test_ac11_cpsat_soft_shelf_life_constraint_and_near_expiry_branch():
    with connection.db_session() as conn:
        # 构造短保超渠道红线工单：确保 CP-SAT 稳定有解绝不 INFEASIBLE，并生成 3 选项处置分支
        jobs = [
            {
                "mo_id": "MO-SHORT-TEST-1",
                "sku_id": "SKU-1002",
                "sku_name": "短保测试礼盒",
                "line_code": "L1",
                "plan_hours": 10.0,
                "due_date": "2026-12-10",
                "shelf_life_days": 14,
                "channel": "重点KA/大型商超",
                "shelf_life_deadline_tenths": 10,  # 故意严苛（1h 截止，10h 完工必超软红线）
            },
            {
                "mo_id": "MO-SHORT-TEST-2",
                "sku_id": "SKU-1005",
                "sku_name": "常规对照品",
                "line_code": "L1",
                "plan_hours": 6.0,
                "due_date": "2026-12-12",
                "shelf_life_days": 180,
                "channel": "线上电商",
            },
        ]
        res = inventory_truth.solve_with_shelf_life_check(conn, jobs, create_branches=True, actor="pytest")
        assert res["solver_meta"]["status"] in ("OPTIMAL", "FEASIBLE")
        assert res["solver_meta"]["solver_fallback"] is False
        by_id = {j["mo_id"]: j for j in res["jobs"]}
        assert by_id["MO-SHORT-TEST-1"].get("shelf_life_risk") is True

        rep = res["shelf_life_report"]
        assert rep["risk_count"] >= 1
        assert len(rep["options"]) == 3
        assert rep["branch_id"].startswith("BR-")

        # 临期批次扫描应返回 waste_risk_amount
        near = inventory_truth.scan_near_expiry_branches(conn, create_branches=True, actor="pytest")
        assert near["near_count"] >= 1
        assert near["waste_risk_amount"] > 0

        # 清理测试创建的分支
        for bid in (rep["branch_id"], near["branch_id"]):
            if bid:
                conn.execute("DELETE FROM plan_branches WHERE branch_id = ?", (bid,))
