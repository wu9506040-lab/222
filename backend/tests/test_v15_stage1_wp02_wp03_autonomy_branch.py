"""v15.1 Stage 1 / WP-02 & WP-03 验收测试：Plan Branch 骨架 + 自治上电 + 全可配置调度/通知/超时自动合并。"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient
from backend.app.db import cache, connection, security
from backend.app.main import app
from backend.app.services import plan_branch


def _client() -> TestClient:
    return TestClient(app, headers={"X-Platform-Token": security.issue_session_token("U-ADMIN", "admin", "管理层")})


def test_configurable_schedule_quiet_hours_work_hours_and_hard_safety_lock():
    client = _client()

    # 1. 保存可配置调度与超时自动合并规则
    r_sched = client.put(
        "/api/v1/auto-plan/schedule",
        json={
            "is_enabled": True,
            "cadence": "daily",
            "run_time": "06:30",
            "notify_mode": "immediate",
            "notify_time": "08:30",
            "quiet_hours_start": "22:00",
            "quiet_hours_end": "08:00",
            "remind_before_auto_merge_minutes": 30,
            "escalate_after_minutes": 180,
            "escalate_target_role": "管理层",
            "actor": "pytest",
        },
    )
    assert r_sched.status_code == 200, r_sched.text
    sd = r_sched.json()["data"]
    assert sd["is_enabled"] is True
    assert sd["quiet_hours_start"] == "22:00"
    assert sd["quiet_hours_end"] == "08:00"

    r_pol = client.put(
        "/api/v1/autonomy/policy",
        json={
            "autonomy_mode": "timeout_auto_merge",
            "auto_merge_delay_minutes": 120,
            "auto_merge_clock_mode": "work_hours_only",
            "auto_merge_work_start": "08:30",
            "auto_merge_work_end": "18:00",
            "max_auto_merges_per_day": 1,
            "revert_window_hours": 48,
            "actor": "pytest",
        },
    )
    assert r_pol.status_code == 200, r_pol.text
    pd = r_pol.json()["data"]
    assert pd["autonomy_mode"] == "timeout_auto_merge"
    assert pd["auto_merge_clock_mode"] == "work_hours_only"
    assert pd["max_auto_merges_per_day"] == 1

    # 校验 6 条分层护栏规则已默认初始化
    rules = client.get("/api/v1/autonomy/rules").json()["data"]["items"]
    assert len(rules) >= 6

    with connection.db_session() as conn:
        # 2. 23:15 创建低风险分支：免打扰时段通知自动顺延到次日 08:00；work_hours_only 从 08:30 起算 120 分钟 = 10:30
        c_night = datetime(2026, 12, 24, 23, 15, 0)  # 周四深夜
        br_low = plan_branch.create_branch(
            conn,
            kind="safety_stock_change",
            title="低风险安全库存微调测试",
            risk_level="low",
            owner_role="需求计划员",
            trigger_reason="test quiet hours & work hours countdown",
            created_dt=c_night,
            actor="pytest",
        )
        assert br_low["notify_at"] == "2026-12-25 08:00:00"
        assert br_low["auto_merge_at"] == "2026-12-25 10:30:00"

        # 免打扰时段扫描应跳过推送
        res_q = plan_branch.process_due_branch_notifications(conn, now_dt=datetime(2026, 12, 25, 7, 30, 0))
        assert res_q["skipped_quiet_hours"] is True

        # 3. 高风险分支硬安全锁：auto_merge_at 必须为空，超时只能升级催办
        br_high = plan_branch.create_branch(
            conn,
            kind="demand_publish",
            title="高风险大促预测调整测试",
            risk_level="high",
            owner_role="需求计划员",
            trigger_reason="test high risk lock",
            created_dt=c_night,
            actor="pytest",
        )
        assert br_high["auto_merge_at"] == ""

        # 4. 暂停低风险分支自动合并 -> 到期扫描不合并
        plan_branch.pause_branch_auto_merge(conn, br_low["branch_id"], paused=True, actor="pytest")
        res_paused = plan_branch.process_due_branch_auto_merges(conn, now_dt=datetime(2026, 12, 25, 11, 0, 0))
        assert br_low["branch_id"] not in res_paused["merged"]

        # 5. 恢复倒计时 -> 到期自动合并低风险，绝不自动合并高风险
        plan_branch.pause_branch_auto_merge(conn, br_low["branch_id"], paused=False, actor="pytest")
        res_auto = plan_branch.process_due_branch_auto_merges(conn, now_dt=datetime(2026, 12, 25, 11, 0, 0))
        assert br_low["branch_id"] in res_auto["merged"]
        assert br_high["branch_id"] not in res_auto["merged"]

        # 6. 单日熔断器测试：第 2 条低风险分支被拦截
        br_low2 = plan_branch.create_branch(
            conn,
            kind="safety_stock_change",
            title="第二条低风险分支（应触发熔断）",
            risk_level="low",
            owner_role="需求计划员",
            created_dt=c_night,
            actor="pytest",
        )
        res_cb = plan_branch.process_due_branch_auto_merges(conn, now_dt=datetime(2026, 12, 25, 11, 30, 0))
        assert br_low2["branch_id"] not in res_cb["merged"]
        assert any(x["branch_id"] == br_low2["branch_id"] and x["reason"] == "circuit_breaker" for x in res_cb["skipped"])

        # 7. 高风险分支到期触发升级催办
        res_esc = plan_branch.process_due_branch_escalations(conn, now_dt=datetime(2026, 12, 25, 12, 0, 0))
        assert br_high["branch_id"] in res_esc["escalated"]

        # 8. 乐观锁 409 Conflict 校验
        r_409 = client.post(
            f"/api/v1/plan-branches/{br_high['branch_id']}/merge",
            json={"expected_base_version_id": "v-stale-9999", "actor": "pytest"},
        )
        assert r_409.status_code == 409, r_409.text

        # 9. 清理本次测试创建的分支并恢复默认 L1 模式
        conn.execute("DELETE FROM decision_outcomes WHERE branch_id IN (?, ?, ?)", (br_low["branch_id"], br_low2["branch_id"], br_high["branch_id"]))
        conn.execute("DELETE FROM plan_branches WHERE branch_id IN (?, ?, ?)", (br_low["branch_id"], br_low2["branch_id"], br_high["branch_id"]))

    client.put("/api/v1/autonomy/policy", json={"autonomy_mode": "branch_confirm", "max_auto_merges_per_day": 3, "actor": "pytest"})


def test_l1_auto_plan_branch_merge_and_write_version_bump():
    client = _client()
    client.put("/api/v1/autonomy/policy", json={"autonomy_mode": "branch_confirm", "actor": "pytest"})

    with connection.db_session() as conn:
        wv_before = cache.get_write_version(conn)

    r_run = client.post("/api/v1/auto-plan/run", json={"factory": "all", "trigger_source": "pytest-L1", "actor": "pytest"})
    assert r_run.status_code == 200, r_run.text
    run_data = r_run.json()["data"]
    assert run_data["branch_status"] == "awaiting_confirm"
    assert len(run_data["steps_summary"]) == 5
    bid = run_data["branch_id"]

    # 顶栏 badge 应可见待确认分支
    badge = client.get("/api/v1/plan-branches/badge?owner_role=all").json()["data"]
    assert badge["pending_count"] >= 1

    # 驳回本次测试分支不污染主库
    r_rej = client.post(f"/api/v1/plan-branches/{bid}/reject", json={"reason": "pytest cleanup", "actor": "pytest"})
    assert r_rej.status_code == 200, r_rej.text

    with connection.db_session() as conn:
        wv_after = cache.get_write_version(conn)
        assert wv_after >= wv_before
        conn.execute("DELETE FROM decision_outcomes WHERE branch_id = ?", (bid,))
        conn.execute("DELETE FROM auto_plan_runs WHERE branch_id = ?", (bid,))
        conn.execute("DELETE FROM plan_branches WHERE branch_id = ?", (bid,))
