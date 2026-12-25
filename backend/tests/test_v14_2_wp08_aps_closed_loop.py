"""v14.2 Track 3 (WP-06/WP-07 APS + WP-08 Full) 综合回归验收测试。

覆盖 5 大硬性验收维度：
1. 一键少洗线排顺持久化：落库 pinned_start_date/pinned_start_hour，Toast 节省口径 == KPI 前后差值，F5 刷新后 100% 保持；
2. 真“提前 N 天锁住 + 主管解锁可拖”：D2 冻结工单未解冻禁拖 (422)，管理层/排程主管授权解冻写 audit_logs 后可拖至 D5 (200)，
   非主管角色（需求计划员/销售员）返 403，匿名返 401，且 freeze_days = 0 生效；
3. 派工单闭环：领料单按 (start_date, 自然产线序, mo_id) 累加扣减，全部物料满足 SUM(req where status=='库存充足') <= on_hand；
   Sheet 1 与 Sheet 2 冻结态 0 冲突；无 L3 L3 / L4 L4 重复产线前缀；
4. 旺季压测 → WIP 报工 → WIP -DONE 拆单（写 exec_status='已完工'）→ 无损还原，恢复精确初始 MO 集合且 0 残留 -DONE；
5. 白盒追溯与救火 3 方案：销售金额=qty*unit_price（无 gross_margin_yuan 贴皮），加班费率取自 planning_policy（非硬编码 240），
   Option 3 正确读取 vendors，缺料工单隐藏/禁用加班抢产，以及全链路自然产线排序 L1..L12。
"""

from __future__ import annotations

import shutil
from collections import defaultdict
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.db import connection, security
from backend.app.db.cache import bump_write_version
from backend.app.main import app
from backend.app.services import aps


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """在独立临时 SQLite 副本上运行测试，绝不污染 var/platform.db。"""
    from backend.app.main import ensure_platform_ready
    import sys

    src_db = sys.modules["conftest"]._GOLDEN_DB_PATH
    assert src_db is not None and src_db.is_file()
    dst_db = tmp_path / "platform_wp08_test.db"
    shutil.copy2(src_db, dst_db)
    monkeypatch.setenv("PLATFORM_DB_PATH", str(dst_db))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    ensure_platform_ready()
    with connection.db_session() as conn:
        bump_write_version(conn)
    with TestClient(app) as client:
        yield client, dst_db
    with connection.db_session() as conn:
        bump_write_version(conn)


def _hdr(role: str, user_id: str = "U-TEST", username: str = "tester") -> dict[str, str]:
    tok = security.issue_session_token(user_id, username, role)
    return {"X-Platform-Token": tok}


def _kpi_setup_cip(ov: dict) -> float:
    return aps._total_setup_cip_hours(ov)


# --------------------------------------------------------------------------- #
# 1. 一键少洗线排顺：真实生效、口径自洽、刷新持久化
# --------------------------------------------------------------------------- #


def test_optimize_sequence_persists_and_matches_kpi_delta(isolated_client):
    client, _ = isolated_client
    hdr = _hdr("排程主管", "U-SCHED", "scheduler")

    before_ov = client.get("/api/v1/aps/overview?factory=all&horizon_days=14", headers=hdr).json()["data"]
    before_kpi = _kpi_setup_cip(before_ov)

    r_opt = client.post(
        "/api/v1/aps/optimize-sequence",
        json={"factory": "all", "horizon_days": 14, "actor": "测试排程主管"},
        headers=hdr,
    )
    assert r_opt.status_code == 200, r_opt.text
    opt_data = r_opt.json()["data"]
    sq = opt_data["sequence_summary"]

    after_kpi = _kpi_setup_cip(opt_data)
    assert abs(sq["setup_before_hours"] - before_kpi) <= 0.02
    assert abs(sq["setup_after_hours"] - after_kpi) <= 0.02
    expected_saved = round(max(0.0, before_kpi - after_kpi), 2)
    assert abs(sq["saved_hours"] - expected_saved) <= 0.02

    # 校验排顺结果确实持久化到了 work_orders（pinned_start_date 非空）
    with connection.db_session() as conn:
        pinned_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM work_orders WHERE COALESCE(pinned_start_date, '') != '' AND manual_override_note LIKE '智能排顺#%'"
            ).fetchone()[0]
        )
    assert pinned_cnt >= 1, "一键少洗线排顺必须持久化 pinned_start_date 到 work_orders"

    # 模拟 F5 硬刷新：重新 GET /api/v1/aps/overview，换线+CIP 与排程起止完全一致
    reloaded_ov = client.get("/api/v1/aps/overview?factory=all&horizon_days=14", headers=hdr).json()["data"]
    reloaded_kpi = _kpi_setup_cip(reloaded_ov)
    assert abs(reloaded_kpi - after_kpi) <= 0.02, f"F5 刷新后换线+CIP 发生漂移: {after_kpi} vs {reloaded_kpi}"
    assert reloaded_ov["active_plan"]["setup_hours"] == opt_data["active_plan"]["setup_hours"]
    assert reloaded_ov["active_plan"]["cip_hours"] == opt_data["active_plan"]["cip_hours"]


# --------------------------------------------------------------------------- #
# 2. 真“提前 N 天锁住 + 主管解锁可拖” + RBAC + freeze_days = 0
# --------------------------------------------------------------------------- #


def test_supervisor_unfreeze_and_freeze_days_zero(isolated_client):
    client, _ = isolated_client
    admin_hdr = _hdr("管理层", "U-ADMIN", "admin")
    sched_hdr = _hdr("排程主管", "U-SCHED", "scheduler")
    planner_hdr = _hdr("需求计划员", "U-PLAN", "planner")
    sales_hdr = _hdr("销售员", "U-SALES", "sales")

    ov0 = client.get("/api/v1/aps/overview?factory=all&horizon_days=14", headers=admin_hdr).json()["data"]
    assert ov0["freeze_days"] == 3
    day_labels = ov0["day_labels"]
    d5_date = day_labels[4]["date"]  # D5 (弹性区)
    d2_date = day_labels[1]["date"]  # D2 (冻结区)

    # 找到一笔落在 D1-D3（优先 D2，其次 D1/D3）的已排产工单
    frozen_candidates = [
        it
        for it in ov0["active_plan"]["items"]
        if it.get("status") == "已排产" and it.get("start_day") is not None and int(it["start_day"]) < 3
    ]
    assert len(frozen_candidates) >= 1, "应存在前 3 天冻结区内的工单"
    d2_job = next((it for it in frozen_candidates if int(it["start_day"]) == 1), frozen_candidates[0])
    mo_id = d2_job["mo_id"]
    line_code = d2_job["line_code"]

    # 未解冻前，拖拽该冻结区工单至 D5 必须被后端 422 拦截
    r_deny_drag = client.post(
        f"/api/v1/aps/work-orders/{mo_id}/drag-move",
        json={"target_line_code": line_code, "target_start_date": d5_date, "actor": "排程主管"},
        headers=sched_hdr,
    )
    assert r_deny_drag.status_code == 422, f"未解冻的冻结区工单不应允许拖拽: {r_deny_drag.text}"

    # 匿名调用解冻 -> 401；非主管（需求计划员 / 销售员）调用解冻 -> 403
    assert client.post(f"/api/v1/aps/orders/{mo_id}/unfreeze", json={"reason": "测试"}).status_code == 401
    assert client.post(f"/api/v1/aps/orders/{mo_id}/unfreeze", json={"reason": "测试"}, headers=planner_hdr).status_code == 403
    assert client.post(f"/api/v1/aps/orders/{mo_id}/unfreeze", json={"reason": "测试"}, headers=sales_hdr).status_code == 403

    # 空原因 -> 422
    assert (
        client.post(f"/api/v1/aps/orders/{mo_id}/unfreeze", json={"reason": "   "}, headers=sched_hdr).status_code == 422
    )

    # 排程主管授权临时解冻 -> 200 并写入 audit_logs
    r_unf = client.post(
        f"/api/v1/aps/orders/{mo_id}/unfreeze",
        json={"reason": "VIP 年货急单插队重排", "factory": "all", "horizon_days": 14},
        headers=sched_hdr,
    )
    assert r_unf.status_code == 200, r_unf.text
    assert r_unf.json()["data"]["unfrozen"] is True

    with connection.db_session() as conn:
        audit_row = conn.execute(
            "SELECT action_type, target_obj, notes FROM audit_logs WHERE action_type = '主管授权临时解冻' AND target_obj LIKE ? ORDER BY id DESC LIMIT 1",
            (f"{mo_id}%",),
        ).fetchone()
    assert audit_row is not None, "主管解冻必须写入 audit_logs 审计日志"
    assert "VIP 年货急单" in str(audit_row["notes"])

    # 解冻后立即将原 D2 工单拖至 D5 -> 200 成功
    r_ok_drag = client.post(
        f"/api/v1/aps/work-orders/{mo_id}/drag-move",
        json={"target_line_code": line_code, "target_start_date": d5_date, "actor": "排程主管"},
        headers=sched_hdr,
    )
    assert r_ok_drag.status_code == 200, f"解冻后拖拽至 D5 应成功: {r_ok_drag.text}"
    assert r_ok_drag.json()["data"]["target_start_date"] == d5_date

    # 验证 freeze_days = 0 真正生效（取消 max(1, ...) 限制）
    r_pol0 = client.put(
        "/api/v1/policies/shared",
        json={"updates": {"freeze_days": 0}, "actor": "张厂长"},
        headers=admin_hdr,
    )
    assert r_pol0.status_code == 200, r_pol0.text
    ov_fd0 = client.get("/api/v1/aps/overview?factory=all&horizon_days=14", headers=admin_hdr).json()["data"]
    assert ov_fd0["freeze_days"] == 0, f"freeze_days=0 不应被夹回 1，实际为 {ov_fd0['freeze_days']}"

    # freeze_days=0 时，将弹性工单拖入 D2 应成功（不再被冻结区拦截）
    r_drag_d2 = client.post(
        f"/api/v1/aps/work-orders/{mo_id}/drag-move",
        json={"target_line_code": line_code, "target_start_date": d2_date, "actor": "排程主管"},
        headers=admin_hdr,
    )
    assert r_drag_d2.status_code == 200, f"freeze_days=0 时应允许拖入 D2: {r_drag_d2.text}"


# --------------------------------------------------------------------------- #
# 3. 派工单领料累加不超卖 + Sheet1/Sheet2 冻结口径 0 冲突 + 无重复产线前缀
# --------------------------------------------------------------------------- #


def test_dispatch_sheet_picking_no_oversell_unified_freeze_and_no_dup_prefix(isolated_client):
    client, _ = isolated_client
    hdr = _hdr("排程主管", "U-SCHED", "scheduler")

    # 人为收紧部分共享物料库存，确保触发跨多张工单的累加争抢，验证绝不超卖
    with connection.db_session() as conn:
        first_mats = conn.execute(
            """
            SELECT bi.material_id, COUNT(DISTINCT w.mo_id) AS cnt
            FROM work_orders w
            JOIN bom_items bi ON bi.sku_id = w.sku_id
            WHERE COALESCE(w.exec_status, '') != '已完工'
            GROUP BY bi.material_id
            HAVING cnt >= 2
            ORDER BY cnt DESC
            LIMIT 2
            """
        ).fetchall()
        for fm in first_mats:
            conn.execute(
                "UPDATE material_inventory SET on_hand = 200.0 WHERE material_id = ?",
                (str(fm["material_id"]),),
            )
        bump_write_version(conn)

    r_ds = client.get("/api/v1/aps/dispatch-sheet?factory=all&target_date=all&line_code=all", headers=hdr)
    assert r_ds.status_code == 200, r_ds.text
    ds = r_ds.json()["data"]

    # A) 领料单累加不超卖硬不变量：对全部物料 SUM(req_qty where status == '库存充足') <= on_hand
    sum_ok_by_mat: dict[str, float] = defaultdict(float)
    on_hand_by_mat: dict[str, float] = {}
    shortage_rows = 0
    for pr in ds["picking_rows"]:
        mid = str(pr["material_id"])
        on_hand_by_mat[mid] = float(pr["on_hand"])
        if pr["status"] == "库存充足":
            sum_ok_by_mat[mid] += float(pr["required_qty"])
        elif str(pr["status"]).startswith("缺料("):
            shortage_rows += 1

    assert len(ds["picking_rows"]) > 0
    for mid, ok_sum in sum_ok_by_mat.items():
        oh = on_hand_by_mat[mid]
        assert ok_sum <= oh + 1e-3, f"物料 {mid} 领料单超卖！标记库存充足合计 {ok_sum} > 实际在库 {oh}"
    if first_mats:
        assert shortage_rows >= 1, "压紧共享物料库存后，累加扣减应诚实标出「缺料(缺口 X)」"

    # B) Sheet 1 (daily_plan_rows) vs Sheet 2 (dispatch_rows) 冻结口径 0 冲突
    sheet2_frozen = {str(r["mo_id"]): bool(r["is_frozen"]) for r in ds["dispatch_rows"]}
    conflicts = []
    for dr in ds["daily_plan_rows"]:
        mid = str(dr["mo_id"])
        if mid in sheet2_frozen and bool(dr["is_frozen"]) != sheet2_frozen[mid]:
            conflicts.append((mid, dr["plan_date"], dr["is_frozen"], sheet2_frozen[mid]))
    assert conflicts == [], f"Sheet 1 与 Sheet 2 存在冻结口径冲突: {conflicts}"

    # C) 无 L3 L3 / L4 L4 等重复产线前缀
    all_line_names = (
        [r["line_name"] for r in ds["daily_plan_rows"]]
        + [r["line_name"] for r in ds["dispatch_rows"]]
        + [r["line_name"] for r in ds["picking_rows"]]
        + [x["line_name"] for x in ds["available_lines"]]
    )
    for ln in all_line_names:
        parts = str(ln or "").strip().split()
        assert not (len(parts) >= 2 and parts[0].upper() == parts[1].upper()), f"发现重复产线前缀: {ln}"


# --------------------------------------------------------------------------- #
# 4. 旺季压测 → WIP -DONE 拆单(写 exec_status) → 无损还原
# --------------------------------------------------------------------------- #


def test_peak_stress_wip_split_exec_status_and_lossless_restore(isolated_client):
    client, _ = isolated_client
    hdr = _hdr("管理层", "U-ADMIN", "admin")

    with connection.db_session() as conn:
        init_rows = {
            str(r["mo_id"]): (
                float(r["plan_qty"]),
                float(r["plan_hours"]),
                str(r["wip_status"] or "未开工"),
                str(r["exec_status"] or "未开工"),
            )
            for r in conn.execute("SELECT mo_id, plan_qty, plan_hours, wip_status, exec_status FROM work_orders").fetchall()
        }
    assert len(init_rows) > 0
    assert not any(mid.endswith("-DONE") for mid in init_rows)

    # 1. 开启旺季满载压测
    r_on = client.post("/api/v1/aps/load-profile/toggle", json={"enable": True, "actor": "张厂长"}, headers=hdr)
    assert r_on.status_code == 200, r_on.text
    assert r_on.json()["data"]["mode"] == "peak_stress"

    # 2. 对一笔原始工单和一笔压测工单分别执行 WIP 报工 + WIP -DONE 拆单
    orig_mo_id = next(iter(init_rows.keys()))
    peak_mo_id = "MO-PEAK-L4-01"
    for target_mo in (orig_mo_id, peak_mo_id):
        with connection.db_session() as conn:
            pq = float(conn.execute("SELECT plan_qty FROM work_orders WHERE mo_id = ?", (target_mo,)).fetchone()[0])
        comp = round(pq * 0.4, 0)
        r_wip = client.post(
            f"/api/v1/aps/work-orders/{target_mo}/wip-progress",
            json={"completed_qty": comp},
            headers=hdr,
        )
        assert r_wip.status_code == 200, r_wip.text
        r_sp = client.post(
            f"/api/v1/aps/work-orders/{target_mo}/split-wip",
            json={},
            headers=hdr,
        )
        assert r_sp.status_code == 200, r_sp.text
        done_id = f"{target_mo}-DONE"
        with connection.db_session() as conn:
            done_row = conn.execute(
                "SELECT exec_status, wip_status FROM work_orders WHERE mo_id = ?",
                (done_id,),
            ).fetchone()
        assert done_row is not None
        assert str(done_row["exec_status"]) == "已完工", f"-DONE 子单必须写入 exec_status='已完工'，实际: {dict(done_row)}"

    # 3. 一键无损还原
    r_off = client.post("/api/v1/aps/load-profile/toggle", json={"enable": False, "actor": "张厂长"}, headers=hdr)
    assert r_off.status_code == 200, r_off.text
    assert r_off.json()["data"]["mode"] == "normal"

    with connection.db_session() as conn:
        restored_rows = {
            str(r["mo_id"]): (
                float(r["plan_qty"]),
                float(r["plan_hours"]),
                str(r["wip_status"] or "未开工"),
                str(r["exec_status"] or "未开工"),
            )
            for r in conn.execute("SELECT mo_id, plan_qty, plan_hours, wip_status, exec_status FROM work_orders").fetchall()
        }

    assert set(restored_rows.keys()) == set(init_rows.keys()), (
        f"还原后 MO 集合与初始不一致，多出={set(restored_rows) - set(init_rows)}，缺少={set(init_rows) - set(restored_rows)}"
    )
    assert not any(mid.endswith("-DONE") or mid.startswith("MO-PEAK-") for mid in restored_rows)
    for mid, init_vals in init_rows.items():
        assert restored_rows[mid] == init_vals, f"工单 {mid} 字段未完整还原: {restored_rows[mid]} != {init_vals}"


# --------------------------------------------------------------------------- #
# 5. 策略加班费率 + 销售金额口径 + 委外 vendors + 缺料隐加班 + 自然产线排序
# --------------------------------------------------------------------------- #


def test_pegging_policy_overtime_cost_vendors_shortage_and_natural_line_sort(isolated_client):
    client, _ = isolated_client
    hdr = _hdr("管理层", "U-ADMIN", "admin")

    # A) 自然产线排序 L1..L12
    ov = client.get("/api/v1/aps/overview?factory=all&horizon_days=14", headers=hdr).json()["data"]
    line_codes = [ls["line_code"] for ls in ov["active_plan"]["line_summary"]]
    assert line_codes == sorted(line_codes, key=aps._line_sort_key), f"line_summary 未按自然序排列: {line_codes}"
    if "L2" in line_codes and "L10" in line_codes:
        assert line_codes.index("L2") < line_codes.index("L10"), f"L10 不应排在 L2 之前: {line_codes}"

    risk_codes = [x["line_code"] for x in ov["line_risk_summary"]]
    assert risk_codes == sorted(risk_codes, key=aps._line_sort_key)

    ds = client.get("/api/v1/aps/dispatch-sheet?factory=all", headers=hdr).json()["data"]
    ds_codes = [x["line_code"] for x in ds["available_lines"]]
    assert ds_codes == sorted(ds_codes, key=aps._line_sort_key)

    # B) 修改 planning_policy 加班费率 -> pegging-trace 动态读取，不再硬编码 240
    custom_ot_rate = 1500.0
    r_pol = client.put(
        "/api/v1/policies/shared",
        json={"updates": {"overtime_cost_per_hour": custom_ot_rate}, "actor": "张厂长"},
        headers=hdr,
    )
    assert r_pol.status_code == 200, r_pol.text

    normal_job = next(
        it
        for it in ov["active_plan"]["items"]
        if it.get("status") == "已排产" and it.get("kitting_status") != "缺料"
    )
    mo_ok = normal_job["mo_id"]
    tr = client.get(f"/api/v1/aps/work-orders/{mo_ok}/pegging-trace?horizon_days=14", headers=hdr).json()["data"]
    assert tr["found"] is True

    # 销售金额严格等于 qty * unit_price，无 gross_margin_yuan 贴皮
    dp = tr["demand_pegging"]
    assert "gross_margin_yuan" not in dp
    assert abs(dp["revenue_yuan"] - round(dp["plan_qty"] * dp["unit_price"], 1)) <= 0.2

    opt_by_id = {o["option_id"]: o for o in tr["rescue_options"]}
    opt_double = opt_by_id["double_shift"]
    assert opt_double["feasible"] is True
    expected_ot_cost = round(opt_double["saved_hours"] * custom_ot_rate, 0)
    assert opt_double["extra_cost_yuan"] == expected_ot_cost, (
        f"加班费应从 planning_policy 读取 ({expected_ot_cost})，实际 {opt_double['extra_cost_yuan']}"
    )
    assert opt_double["extra_cost_yuan"] != round(opt_double["saved_hours"] * 240.0, 0)

    # Option 3 读取 vendors，必须可用
    opt_sub = opt_by_id["subcontract"]
    assert opt_sub["feasible"] is True, f"Option 3 应读取 subcontracting.vendors 变为可用: {opt_sub}"
    assert opt_sub["action_params"].get("vendor_code")

    # C) 缺料工单：double_shift 标记 hidden_for_shortage=True 且 feasible=False
    shortage_job = next(
        (it for it in ov["active_plan"]["items"] if it.get("status") == "缺料待排" or it.get("kitting_status") == "缺料"),
        None,
    )
    if shortage_job is None:
        with connection.db_session() as conn:
            conn.execute("UPDATE work_orders SET kitting_status = '缺料', shortage_detail = '测试缺料' WHERE mo_id = ?", (mo_ok,))
            bump_write_version(conn)
        shortage_mo = mo_ok
    else:
        shortage_mo = shortage_job["mo_id"]

    tr_s = client.get(f"/api/v1/aps/work-orders/{shortage_mo}/pegging-trace?horizon_days=14", headers=hdr).json()["data"]
    opt_s_double = next(o for o in tr_s["rescue_options"] if o["option_id"] == "double_shift")
    assert opt_s_double["feasible"] is False
    assert opt_s_double.get("hidden_for_shortage") is True
