"""Wave 2B 门禁测试：A14–A23, A28（9 角色权限矩阵、用户建停锁解重置、个人待办 SLA、评论@置顶、按人通知、驳回必填、审计筛选导出、租户隔离与软删除恢复）。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.app.db import security
from backend.app.db.connection import db_session, init_db
from backend.app.db.migrations import ensure_v16_wave2b_collab_schema
from backend.app.db.tenant_context import resolve_tenant_sqlite_path
from backend.app.main import app
from backend.app.services import collaboration_hub, config_center_change_requests, notifications, tenant_manager


def _mk_token(conn, username: str, role: str, tenant_id: str = "default") -> str:
    row = conn.execute("SELECT user_id, username, role FROM local_users WHERE username = ?", (username,)).fetchone()
    if row is None:
        security.create_local_user(
            conn,
            username=username,
            password="Password123",
            display_name=username,
            role=role,
            must_change_password=False,
            actor="admin",
        )
        row = conn.execute("SELECT user_id, username, role FROM local_users WHERE username = ?", (username,)).fetchone()
    _, tv = security.get_user_token_version(conn, str(row["user_id"]))
    return security.issue_session_token(str(row["user_id"]), str(row["username"]), str(row["role"]), token_version=tv, tenant_id=tenant_id)


def _setup_test_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "wave2b.db"
    init_db(db_path)
    with db_session(db_path) as conn:
        row = conn.execute("SELECT user_id FROM local_users WHERE username = 'admin'").fetchone()
        if row is None:
            security.create_local_user(
                conn,
                username="admin",
                password="Password123",
                display_name="管理员",
                role="管理层",
                must_change_password=False,
                actor="bootstrap",
            )
        else:
            conn.execute(
                "UPDATE local_users SET password_hash = ?, is_active = 1 WHERE user_id = ?",
                (security.hash_password("Password123"), str(row["user_id"])),
            )
        ensure_v16_wave2b_collab_schema(conn)
        from backend.app.services import config_center, core_loop, planning_policy

        core_loop.ensure_v8_schema(conn)
        config_center.ensure_config_center_schema(conn)
        planning_policy.ensure_planning_policy_seeded(conn)
    return db_path


def test_wave2b_9_roles_matrix_and_least_privilege_write_gates(tmp_path: Path) -> None:
    db_path = _setup_test_db(tmp_path)
    with db_session(db_path) as conn:
        roles_in_db = {str(r["role"]) for r in conn.execute("SELECT role FROM local_users WHERE is_active = 1").fetchall()}
        assert {"管理层", "销售专员", "采购专员", "仓库管理员", "车间班长", "高管只读"}.issubset(roles_in_db)
        matrix = collaboration_hub.get_rbac_matrix()
        assert len(matrix) == 9
        ro_tok = _mk_token(conn, "boss_ro", "高管只读")
        sales_tok = _mk_token(conn, "sales", "销售专员")
        buyer_tok = _mk_token(conn, "buyer", "采购专员")
        wh_tok = _mk_token(conn, "warehouse", "仓库管理员")
        foreman_tok = _mk_token(conn, "foreman", "车间班长")

    client = TestClient(app)
    with patch("backend.app.config.get_settings") as mock_s:
        mock_s.return_value.db_path = db_path
        mock_s.return_value.database_url = ""
        mock_s.return_value.platform_env = "development"
        mock_s.return_value.allow_demo_auth = False

        # 高管只读不能执行任何写操作
        r_ro = client.post(
            "/api/v1/collab/todos",
            json={"title": "越权测试"},
            headers={"X-Platform-Token": ro_tok},
        )
        assert r_ro.status_code == 403

        # 销售不能建供应商，采购不能建销售单，车间不能做仓库对账
        assert client.post(
            "/api/v1/execution/suppliers",
            json={"supplier_code": "S1", "supplier_name": "测试"},
            headers={"X-Platform-Token": sales_tok},
        ).status_code == 403
        assert client.post(
            "/api/v1/execution/sales-orders",
            json={"customer_name": "C1", "due_date": "2027-01-01", "lines": []},
            headers={"X-Platform-Token": buyer_tok},
        ).status_code == 403
        assert client.post(
            "/api/v1/execution/inventory-book/SKU-1/reconcile",
            headers={"X-Platform-Token": foreman_tok},
        ).status_code == 403

        # 车间班长可上报安灯，销售专员可建客户，高管只读可查看权限矩阵
        assert client.post(
            "/api/v1/execution/andon",
            json={"line_code": "L1", "incident_type": "设备故障", "description": "传感器告警"},
            headers={"X-Platform-Token": foreman_tok},
        ).status_code == 200
        assert client.post(
            "/api/v1/execution/customers",
            json={"customer_code": "C-W2B", "customer_name": "华东商超"},
            headers={"X-Platform-Token": sales_tok},
        ).status_code == 200
        assert client.get("/api/v1/collab/rbac-matrix", headers={"X-Platform-Token": ro_tok}).status_code == 200
        assert wh_tok


def test_wave2b_user_lifecycle_lockout_unlock_and_reset(tmp_path: Path) -> None:
    db_path = _setup_test_db(tmp_path)
    security._LOGIN_FAILURES.clear()
    with db_session(db_path) as conn:
        u = security.create_local_user(
            conn,
            username="ws_worker",
            password="Password123",
            display_name="车间操作员",
            role="车间班长",
            factory_scope="F1",
            must_change_password=False,
            actor="admin",
        )
        uid = u["user_id"]
        login_res = security.login_local_user(conn, username="ws_worker", password="Password123")
        old_tok = login_res["token"]

        # 连续 5 次错误触发锁定
        for _ in range(5):
            with pytest.raises(ValueError, match="账号或密码错误"):
                security.login_local_user(conn, username="ws_worker", password="wrong")
        with pytest.raises(ValueError, match="临时锁定"):
            security.login_local_user(conn, username="ws_worker", password="Password123")

        # 管理员解锁后可正常登录
        unl = security.unlock_local_user(conn, uid, actor="admin")
        assert unl["unlocked"] is True
        assert security.login_local_user(conn, username="ws_worker", password="Password123")["token"]

        # 管理员重置密码后旧令牌版本号失效
        rst = security.reset_local_user_password(conn, uid, new_password="NewPassword456", actor="admin")
        assert rst["reset"] is True
        active, cur_tv = security.get_user_token_version(conn, uid)
        assert active is True
        old_payload = security.verify_session_token(old_tok)
        assert old_payload is not None and int(old_payload["token_version"]) < cur_tv

        # 停用后无法登录且 active=False
        security.deactivate_local_user(conn, uid, actor="admin")
        active_after, _ = security.get_user_token_version(conn, uid)
        assert active_after is False
        with pytest.raises(ValueError, match="账号或密码错误"):
            security.login_local_user(conn, username="ws_worker", password="NewPassword456")


def test_wave2b_todos_comments_mentions_notifications_rejection_and_audit_csv(tmp_path: Path) -> None:
    db_path = _setup_test_db(tmp_path)
    with db_session(db_path) as conn:
        # A16 / A22: 创建逾期指派给 foreman 的待办
        td = collaboration_hub.create_todo(
            conn,
            title="紧急核查 L2 模次保养",
            target_type="work_order",
            target_id="MO-W2B-001",
            assignee_username="foreman",
            priority="高",
            due_at="2020-01-01",
            creator="admin",
        )
        assert td["is_overdue"] is True
        mine = collaboration_hub.list_todos(conn, username="foreman", role="车间班长", scope="mine")
        assert any(x["todo_id"] == td["todo_id"] for x in mine["items"])
        over = collaboration_hub.list_todos(conn, username="foreman", role="车间班长", scope="overdue")
        assert any(x["todo_id"] == td["todo_id"] for x in over["items"])
        claimed = collaboration_hub.claim_todo(conn, td["todo_id"], username="foreman", display_name="赵班长", role="车间班长")
        assert claimed["status"] == "处理中"
        done = collaboration_hub.complete_todo(conn, td["todo_id"], resolution_note="已更换备模恢复生产", actor="赵班长")
        assert done["status"] == "已完成" and done["is_overdue"] is False

        # A21: 评论 @foreman + 置顶拍板结论，自动生成待办并置顶
        cmt = collaboration_hub.create_comment(
            conn,
            target_type="exception",
            target_id="MO-W2B-001",
            author_username="admin",
            author_name="管理员",
            body="同意优先切到 L4 备份线 @foreman 请确认换模时间",
            attachment_name="换模方案.pdf",
            is_pinned_decision=True,
        )
        assert "foreman" in cmt["mentions"]
        assert len(cmt["created_todo_ids"]) == 1
        cmts = collaboration_hub.list_comments(conn, target_type="exception", target_id="MO-W2B-001")
        assert cmts["items"][0]["is_pinned_decision"] is True

        # A18 / A19: 计划变更通知与按人已读隔离 + 已读回执
        ntc = collaboration_hub.emit_plan_change_notice(
            conn,
            event_type="排程重算",
            target_obj="MO-W2B-001",
            summary="L2 切线至 L4 通知",
            target_roles=["车间班长", "管理层"],
            creator="admin",
        )
        n_key = f"NOTICE_{ntc['notice_id']}"
        notifications.mark_notification(conn, notif_key=n_key, status="read", user_id="U-FOREMAN", user_role="车间班长", username="foreman")
        ack = collaboration_hub.ack_plan_change_notice(conn, ntc["notice_id"], username="foreman", display_name="赵班长")
        assert ack["acked"] is True and ack["ack_count"] == 1
        # user_notification_states 与全局隔离
        foreman_st = conn.execute(
            "SELECT status FROM user_notification_states WHERE user_id = ? AND notif_key = ?",
            ("U-FOREMAN", n_key),
        ).fetchone()
        other_st = conn.execute(
            "SELECT status FROM user_notification_states WHERE user_id = ? AND notif_key = ?",
            ("U-SALES", n_key),
        ).fetchone()
        assert foreman_st is not None and foreman_st["status"] == "read"
        assert other_st is None

        # A20: 驳回变更单必须填写原因
        cr = config_center_change_requests.create_config_change_request(
            conn,
            kind="policy",
            patch={"safety_stock_days": 10},
            scenario="安全库存微调测试",
            actor="planner",
        )
        with pytest.raises(ValueError, match="必须填写驳回原因"):
            config_center_change_requests.reject_change_request(conn, cr["cr_no"], actor="admin", reason="   ")
        rej = config_center_change_requests.reject_change_request(conn, cr["cr_no"], actor="admin", reason="当前旺季暂不调整")
        assert rej["status"] == "已驳回"
        assert rej["rejection_reason"] == "当前旺季暂不调整"

        # A23: 审计筛选折叠登录噪声 + CSV 导出
        security.login_local_user(conn, username="admin", password="Password123")
        filtered = collaboration_hub.query_audit_logs(conn, target_obj="MO-W2B-001", hide_login=True)
        assert filtered["total"] >= 3
        assert filtered["hidden_login_count"] >= 1
        assert all(r["action_type"] != "用户密码登录" for r in filtered["items"])
        csv_text = collaboration_hub.export_audit_logs_csv(conn, target_obj="MO-W2B-001", hide_login=True)
        assert csv_text.startswith("\ufeff时间,操作人,动作类型")
        assert "MO-W2B-001" in csv_text


def test_wave2b_tenant_isolation_token_binding_and_soft_delete_restore(tmp_path: Path) -> None:
    base_db = _setup_test_db(tmp_path)
    with db_session(base_db) as conn:
        tenant_manager.create_tenant(conn, "plant_iso", "隔离测试厂", "discrete_mfg", base_db_path=base_db)
        admin_default_tok = _mk_token(conn, "admin", "管理层", tenant_id="default")
        admin_iso_tok = _mk_token(conn, "admin", "管理层", tenant_id="plant_iso")

    client = TestClient(app)
    with (
        patch("backend.app.config.get_settings") as mock_s,
        patch("backend.app.api.routers.platform_p4.get_settings") as mock_p4,
    ):
        mock_s.return_value.db_path = base_db
        mock_s.return_value.database_url = ""
        mock_s.return_value.platform_env = "development"
        mock_s.return_value.allow_demo_auth = False
        mock_p4.return_value = mock_s.return_value

        # 未知租户拒绝 404 且严禁在磁盘创建空库
        r_unknown = client.get("/api/v1/collab/rbac-matrix", headers={"X-Tenant-Id": "ghost_no_such", "X-Platform-Token": admin_default_tok})
        assert r_unknown.status_code == 404
        assert not resolve_tenant_sqlite_path(base_db, "ghost_no_such").exists()

        # 伪造 X-Tenant-Id（default 令牌访问 plant_iso）被拒 403
        r_forge = client.get("/api/v1/collab/rbac-matrix", headers={"X-Tenant-Id": "plant_iso", "X-Platform-Token": admin_default_tok})
        assert r_forge.status_code == 403

        # 正确绑定租户的令牌允许访问
        r_ok = client.get("/api/v1/collab/rbac-matrix", headers={"X-Tenant-Id": "plant_iso", "X-Platform-Token": admin_iso_tok})
        assert r_ok.status_code == 200

        # 删租户无确认标识拦截 422
        r_del_fail = client.delete("/api/v1/platform/tenants/plant_iso", headers={"X-Platform-Token": admin_default_tok})
        assert r_del_fail.status_code == 422

        # 携带正确 confirm_slug 软删除并自动备份
        r_del_ok = client.delete("/api/v1/platform/tenants/plant_iso?confirm_slug=plant_iso", headers={"X-Platform-Token": admin_default_tok})
        assert r_del_ok.status_code == 200
        del_data = r_del_ok.json()["data"]
        assert del_data["soft_deleted"] is True and del_data["recoverable"] is True

        # 恢复软删除租户后可重新访问
        r_restore = client.post("/api/v1/platform/tenants/plant_iso/restore", headers={"X-Platform-Token": admin_default_tok})
        assert r_restore.status_code == 200
        assert r_restore.json()["data"]["status"] == "active"
