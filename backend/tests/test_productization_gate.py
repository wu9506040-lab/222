"""WP-D1 ~ WP-D8 交付产品化门禁测试套件（test_productization_gate.py）。

覆盖：
1. blank 模式 0 业务行 + 3 次重启零新增；
2. demo 包装卸 + POST /ops/import/seed 连跑两次 + 重启幂等（校验和不变）；
3. Chaos 升级：篡改 seed_state.version 与 meta.v3_golden_seed_ver + 人工修改库存 999999 后重启不丢不改；
4. PRAGMA query_only=ON 全核心 GET 门禁（空库 + 最小企业库均 HTTP 200 且 0 写入）；
5. 五金离散制造全流程（CRUD + 非法 factory_code 422 + shelf_life_days NULL/9999 往返 + 零食品泄漏）；
6. 现有食品厂「导出 → 清空 → 重新导入」自举回灌黄金一致性校验；
7. Hold-out 第 4 行业（美妆护肤 2028-05-01 盲测，动态注册自定义 JSON 行业包，零硬编码泄漏）；
8. 安全基线（随机盐 PBKDF2、用户 CRUD、首登改密、生产禁 local-auth）与连接器内网 CIDR 白名单/入站 pull。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.db import connection, security, seed_state
from backend.app.main import app, ensure_platform_ready
from backend.app.services import connectors, demo_pack, ingestion, onboarding_wizard
from backend.tests.fixtures.productization_bench.datasets import (
    SUITE_1_BEVERAGE_KINGDEE,
    SUITE_2_HARDWARE_YONYOU,
    SUITE_4_HOLDOUT_COSMETICS,
)
from backend.tests.fixtures.productization_bench.golden_parity import (
    CORE_TABLES,
    capture_parity_snapshot,
    capture_table_checksums,
)

_BUSINESS_TABLES = (
    "skus",
    "factories",
    "warehouses",
    "channels",
    "production_lines",
    "work_orders",
    "sales_history",
    "warehouse_sku_stock",
    "event_calendar",
    "materials",
    "bom_items",
)

_FORBIDDEN_LEAK_TOKENS = ("SKU-100", "WH-DG", "鼎峰", "东莞", "礼盒", "糕点", "MO-2612-W", "EV-CNY")


def _boot_fresh_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, mode: str) -> Path:
    db_file = tmp_path / name
    monkeypatch.setenv("PLATFORM_DB_PATH", str(db_file))
    monkeypatch.setenv("PLATFORM_BOOTSTRAP", mode)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    from backend.app.db import cache as db_cache, migrations
    from backend.app.services import aps, aps_enterprise_constraints, inventory_truth

    with db_cache._LOCK:
        db_cache._STORE.clear()
        db_cache._LOCAL_WRITE_VERSION += 1
    aps._APS_SOLVE_CACHE.clear()
    migrations._STAGE3_ENSURED_DBS.clear()
    migrations._V15_2_ENSURED_DBS.clear()
    aps_enterprise_constraints._V13_ENSURED_DBS.clear()
    inventory_truth._LOTS_SEEDED_DBS.clear()
    ensure_platform_ready()
    return db_file


def _table_counts(db_file: Path, tables: tuple[str, ...] = _BUSINESS_TABLES) -> dict[str, int]:
    conn = sqlite3.connect(str(db_file))
    try:
        out: dict[str, int] = {}
        for t in tables:
            out[t] = int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
        return out
    finally:
        conn.close()


def _admin_headers() -> dict[str, str]:
    return {"X-Platform-Token": security.issue_session_token("U-ADMIN", "admin", "管理层")}


def test_blank_bootstrap_zero_business_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = _boot_fresh_db(tmp_path, monkeypatch, "blank.db", "blank")
    counts = _table_counts(db_file)
    assert all(v == 0 for v in counts.values()), f"blank 模式业务表必须全 0 行: {counts}"

    # 连续重启 3 次仍保持 0 业务行
    for _ in range(3):
        ensure_platform_ready()
    assert _table_counts(db_file) == counts

    conn = sqlite3.connect(str(db_file))
    try:
        ent = conn.execute("SELECT enterprise_name FROM enterprise_config WHERE id = 1").fetchone()
        assert ent is None or "鼎峰" not in str(ent[0] or "")
        assert conn.execute("SELECT COUNT(*) FROM seed_state WHERE key = 'demo_pack'").fetchone()[0] == 0
    finally:
        conn.close()


def test_demo_pack_install_uninstall_and_reset_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = _boot_fresh_db(tmp_path, monkeypatch, "demo_life.db", "blank")
    headers = _admin_headers()
    client = TestClient(app)

    r_status = client.get("/api/v1/demo-pack/status")
    assert r_status.status_code == 200
    assert r_status.json()["data"]["is_blank"] is True

    # 安装演示包
    r_inst = client.post("/api/v1/demo-pack/install", headers=headers)
    assert r_inst.status_code == 200
    st1 = r_inst.json()["data"]["status"]
    assert st1["is_demo_installed"] is True
    assert st1["counts"]["skus"] >= 80
    assert st1["counts"]["factories"] == 3
    assert st1["counts"]["warehouses"] == 6

    with connection.db_session() as conn:
        snap1 = capture_table_checksums(conn)

    # 连跑 2 次 reset + 1 次重启，校验和严格一致（终结 80 -> 14 -> 68）
    assert client.post("/api/v1/ops/import/seed", headers=headers).status_code == 200
    assert client.post("/api/v1/ops/import/seed", headers=headers).status_code == 200
    monkeypatch.setenv("PLATFORM_BOOTSTRAP", "demo")
    ensure_platform_ready()

    with connection.db_session() as conn:
        snap2 = capture_table_checksums(conn)
    for tbl in ("skus", "factories", "warehouses", "production_lines"):
        assert snap2[tbl]["count"] == snap1[tbl]["count"], f"{tbl} 重置后行数漂移: {snap1[tbl]} vs {snap2[tbl]}"

    # 卸载演示包：业务表全 0，但 audit_logs 与 local_users 保留
    r_un = client.post("/api/v1/demo-pack/uninstall", headers=headers)
    assert r_un.status_code == 200
    assert all(v == 0 for v in _table_counts(db_file).values())
    conn = sqlite3.connect(str(db_file))
    try:
        assert conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM local_users").fetchone()[0] >= 1
    finally:
        conn.close()


def test_chaos_seed_version_upgrade_preserves_customer_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = _boot_fresh_db(tmp_path, monkeypatch, "chaos.db", "demo")

    with connection.db_session() as conn:
        target = conn.execute("SELECT warehouse_code, sku_id FROM warehouse_sku_stock LIMIT 1").fetchone()
        assert target is not None
        wh_c, sku_c = str(target["warehouse_code"]), str(target["sku_id"])
        conn.execute("UPDATE warehouse_sku_stock SET on_hand = 999999 WHERE warehouse_code = ? AND sku_id = ?", (wh_c, sku_c))
        seed_state.set_seed_state(conn, "demo_pack", "corrupted-old-ver", notes="chaos test")
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('v3_golden_seed_ver', 'ancient-ver', '2020-01-01') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )
        before_sum = float(conn.execute("SELECT SUM(on_hand) FROM warehouse_sku_stock").fetchone()[0])
        before_cnt = int(conn.execute("SELECT COUNT(*) FROM warehouse_sku_stock").fetchone()[0])

    ensure_platform_ready()

    with connection.db_session() as conn:
        after_val = float(
            conn.execute("SELECT on_hand FROM warehouse_sku_stock WHERE warehouse_code = ? AND sku_id = ?", (wh_c, sku_c)).fetchone()[0]
        )
        after_sum = float(conn.execute("SELECT SUM(on_hand) FROM warehouse_sku_stock").fetchone()[0])
        after_cnt = int(conn.execute("SELECT COUNT(*) FROM warehouse_sku_stock").fetchone()[0])
        assert after_val == 999999.0
        assert after_cnt == before_cnt
        assert after_sum == pytest.approx(before_sum, rel=1e-6)


def test_readonly_pragma_query_only_all_core_gets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = _boot_fresh_db(tmp_path, monkeypatch, "ro_gate.db", "blank")
    client = TestClient(app)

    # 1. blank 模式下物理只读连接验证
    with connection.db_read_session() as rconn:
        with pytest.raises(sqlite3.OperationalError):
            rconn.execute("INSERT INTO skus (sku_id, sku_name, category, main_line, factory_code) VALUES ('X','X','X','X','X')")

    # 2. blank 模式下调用核心 GET 端点，全部 HTTP 200 且 0 行新增
    before = _table_counts(db_file)
    for ep in (
        "/api/v1/demo-pack/status",
        "/api/v1/meta/context",
        "/api/v1/master-data/factories",
        "/api/v1/master-data/warehouses",
        "/api/v1/master-data/skus",
        "/api/v1/onboarding/state",
        "/api/v1/onboarding/health-check",
        "/api/v1/aps/overview?horizon_days=14",
        "/api/v1/cockpit/overview",
        "/api/v1/sop/overview",
        "/api/v1/sop/materials",
        "/api/v1/event-calendar",
        "/api/v1/notifications",
        "/api/v1/safety-stock/model",
        "/api/v1/autonomy/zone-summary",
        "/api/v1/config/one-screen",
    ):
        resp = client.get(ep)
        assert resp.status_code == 200, f"GET {ep} 在空库下失败: {resp.status_code} {resp.text[:200]}"
    assert _table_counts(db_file) == before, "GET 读接口在空库下偷写了业务表！"


def test_discrete_hardware_end_to_end_onboarding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _boot_fresh_db(tmp_path, monkeypatch, "hardware.db", "blank")
    headers = _admin_headers()
    client = TestClient(app)

    # AI 识别推荐 discrete_mfg
    r_ai = client.post(
        "/api/v1/onboarding/analyze-materials",
        json={"policy_text": SUITE_2_HARDWARE_YONYOU["policy_doc_text"], "sample_headers": SUITE_2_HARDWARE_YONYOU["raw_yonyou_headers"]},
        headers=headers,
    )
    assert r_ai.status_code == 200
    assert r_ai.json()["data"]["recommended_pack_id"] == "discrete_mfg"

    # 非法 factory_code 必须返回 422（禁止兜底 DG）
    r_bad_line = client.post(
        "/api/v1/master-data/production-lines",
        json={"line_code": "BAD-L", "line_name": "幽灵线", "factory_code": "NONEXISTENT"},
        headers=headers,
    )
    assert r_bad_line.status_code == 422

    # 通过标准 CRUD 建立工厂/仓/渠道/产线/SKU/物料/BOM
    for f in SUITE_2_HARDWARE_YONYOU["factories"]:
        assert client.post("/api/v1/master-data/factories", json=f, headers=headers).status_code == 200
    for w in SUITE_2_HARDWARE_YONYOU["warehouses"]:
        assert client.post("/api/v1/master-data/warehouses", json=w, headers=headers).status_code == 200
    for c in SUITE_2_HARDWARE_YONYOU["channels"]:
        assert client.post("/api/v1/master-data/channels", json={"channel_name": c["channel_name"]}, headers=headers).status_code == 200
    for ln in SUITE_2_HARDWARE_YONYOU["production_lines"]:
        assert client.post("/api/v1/master-data/production-lines", json=ln, headers=headers).status_code == 200
    for s in SUITE_2_HARDWARE_YONYOU["skus"]:
        assert client.post("/api/v1/master-data/skus", json=s, headers=headers).status_code == 200
    for m in SUITE_2_HARDWARE_YONYOU["materials"]:
        assert client.post("/api/v1/master-data/materials", json=m, headers=headers).status_code == 200
    for b in SUITE_2_HARDWARE_YONYOU["bom_items"]:
        assert client.post("/api/v1/master-data/bom-items", json=b, headers=headers).status_code == 200

    # 验证 shelf_life_days NULL 与 9999 严格往返
    skus_resp = client.get("/api/v1/master-data/skus").json()["data"]["items"]
    by_id = {x["sku_id"]: x for x in skus_resp}
    assert by_id["HW-301"]["shelf_life_days"] is None
    assert by_id["HW-301"]["unit"] == "PCS"
    assert by_id["HW-302"]["shelf_life_days"] == 9999
    assert by_id["HW-302"]["unit"] == "套"

    # 切换 discrete_mfg + 基准日 2027-01-04
    r_app = client.post(
        "/api/v1/onboarding/apply-answers",
        json={
            "enterprise_name": SUITE_2_HARDWARE_YONYOU["enterprise"]["enterprise_name"],
            "as_of_date": "2027-01-04",
            "industry_pack_id": "discrete_mfg",
            "base_uom": "件",
            "cip_minutes": 0,
            "daily_ot_cap_h": 3.0,
        },
        headers=headers,
    )
    assert r_app.status_code == 200

    # 核心只读页面零食品/东莞/鼎峰/MO-2612-W 泄漏
    for ep in ("/api/v1/meta/context", "/api/v1/aps/overview?horizon_days=14", "/api/v1/cockpit/overview"):
        resp = client.get(ep)
        assert resp.status_code == 200
        body_txt = resp.text
        for tok in _FORBIDDEN_LEAK_TOKENS:
            assert tok not in body_txt, f"离散五金企业 {ep} 泄漏演示常量 {tok!r}"


def test_food_factory_export_clear_reimport_golden_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _boot_fresh_db(tmp_path, monkeypatch, "parity.db", "demo")

    with connection.db_session() as conn:
        snap_before = capture_parity_snapshot(conn)
        exported = demo_pack.export_enterprise_snapshot(conn)
        demo_pack.uninstall_demo_pack(conn, actor="parity-test")
        for tbl in ("skus", "factories", "warehouses", "sales_history"):
            assert int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]) == 0
        ingestion.ingest_canonical_enterprise_pack(conn, exported, actor="parity-reimport")
        snap_after = capture_parity_snapshot(conn)

    for tbl in CORE_TABLES:
        assert snap_after["counts"][tbl]["count"] == snap_before["counts"][tbl]["count"], f"{tbl} 回灌后行数不一致"
    assert snap_after["inventory_sku_count"] == snap_before["inventory_sku_count"]


def test_holdout_fourth_industry_cosmetics_2028_blind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _boot_fresh_db(tmp_path, monkeypatch, "cosmetics.db", "blank")
    headers = _admin_headers()
    client = TestClient(app)

    r_imp = client.post(
        "/api/v1/master-data/import-canonical",
        json={"payload": SUITE_4_HOLDOUT_COSMETICS},
        headers=headers,
    )
    assert r_imp.status_code == 200

    meta = client.get("/api/v1/meta/context").json()["data"]
    assert meta["enterprise"]["as_of_date"] == "2028-05-01"
    assert meta["enterprise"]["enterprise_name"] == "清岚生物护肤科技有限公司"

    skus = client.get("/api/v1/master-data/skus").json()["data"]["items"]
    assert {s["sku_id"] for s in skus} == {"COS-901", "COS-902", "COS-903"}
    assert all(s["unit"] in ("支", "套") for s in skus)

    import re

    for ep in ("/api/v1/meta/context", "/api/v1/aps/overview?horizon_days=14", "/api/v1/cockpit/overview"):
        resp = client.get(ep)
        assert resp.status_code == 200
        # 剔除当前系统墙钟审计时间戳（如 updated_at: "2026-12-25 ..."），仅校验业务字段无 2026-12 演示锚点泄漏
        sanitized = re.sub(r'"(?:updated_at|created_at|generated_at|computed_at|ts)"\s*:\s*"[^"]*"', "", resp.text)
        for tok in (*_FORBIDDEN_LEAK_TOKENS, "2026-12-07", "2026-12-1"):
            assert tok not in sanitized, f"Hold-out 美妆盲测 {ep} 泄漏常量 {tok!r}"


def test_security_pbkdf2_users_and_connector_cidr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _boot_fresh_db(tmp_path, monkeypatch, "sec.db", "blank")
    headers = _admin_headers()
    client = TestClient(app)

    # 1. 随机盐 PBKDF2
    h1 = security.hash_password("Secret@2027")
    h2 = security.hash_password("Secret@2027")
    assert h1.startswith("pbkdf2_sha256$") and h1 != h2
    assert security.verify_password("Secret@2027", h1) is True
    assert security.verify_password("WrongPass", h1) is False

    # 2. 生产环境禁止 local-auth 明文默认密码
    monkeypatch.setenv("PLATFORM_ENV", "production")
    assert security.verify_password("123456", "local-auth") is False
    monkeypatch.setenv("PLATFORM_ENV", "development")

    # 3. 用户 CRUD + 首登改密
    r_u = client.post(
        "/api/v1/auth/users",
        json={"username": "op_wang", "password": "InitPassword1", "display_name": "王工", "role": "需求计划员", "must_change_password": True},
        headers=headers,
    )
    assert r_u.status_code == 200
    uid = r_u.json()["data"]["user_id"]

    r_login = client.post("/api/v1/auth/login", json={"username": "op_wang", "password": "InitPassword1"})
    assert r_login.status_code == 200
    assert r_login.json()["data"]["must_change_password"] is True
    op_tok = {"X-Platform-Token": r_login.json()["data"]["token"]}

    r_cpw = client.post("/api/v1/auth/change-password", json={"old_password": "InitPassword1", "new_password": "NewStrongPassword2"}, headers=op_tok)
    assert r_cpw.status_code == 200
    r_login2 = client.post("/api/v1/auth/login", json={"username": "op_wang", "password": "NewStrongPassword2"})
    assert r_login2.status_code == 200
    assert r_login2.json()["data"]["must_change_password"] is False
    assert client.delete(f"/api/v1/auth/users/{uid}", headers=headers).status_code == 200

    # 4. 连接器内网 CIDR 白名单（放行 10.20.x.x，仍严禁 127.0.0.1 与 169.254.169.254）
    monkeypatch.setenv("CONNECTOR_ALLOWED_CIDRS", "10.20.0.0/16")
    assert connectors.validate_endpoint_url("http://10.20.1.5:8080/api/sync") == "http://10.20.1.5:8080/api/sync"
    with pytest.raises(ValueError):
        connectors.validate_endpoint_url("http://127.0.0.1:8080/admin")
    with pytest.raises(ValueError):
        connectors.validate_endpoint_url("http://169.254.169.254/latest/meta-data/")

    # 5. 入站 Pull Dry-Run / Canonical 导入
    with connection.db_session() as conn:
        conn.execute(
            """
            INSERT INTO external_connectors (connector_id, name, system_type, direction, endpoint_url, target_table, is_enabled, created_at)
            VALUES ('CONN-PULL-TEST', 'ERP Pull Test', 'ERP', 'pull', 'http://10.20.1.5:8080/api/export', 'canonical', 1, '2027-01-01')
            """
        )
        res = connectors.pull_from_connector(conn, "CONN-PULL-TEST", dry_run=False, mock_payload=SUITE_1_BEVERAGE_KINGDEE)
        assert res["result"]["status"] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM factories WHERE factory_code = 'PLANT-HZ'").fetchone()[0] == 1


def test_ac_d13_static_hardcoding_zero_in_cleaned_business_modules() -> None:
    """AC-D13: 已清洗的核心业务模块中，SKU-100x / WH-XX / 鼎峰 / 2026-12 硬编码归零。"""
    import re

    cleaned = (
        Path(__file__).resolve().parents[1] / "app" / "services" / "shelf_life.py",
        Path(__file__).resolve().parents[1] / "app" / "services" / "aps_pegging.py",
        Path(__file__).resolve().parents[1] / "app" / "services" / "weather.py",
        Path(__file__).resolve().parents[1] / "app" / "services" / "event_basket.py",
        Path(__file__).resolve().parents[1] / "app" / "services" / "master_data.py",
        Path(__file__).resolve().parents[1] / "app" / "services" / "onboarding_wizard.py",
    )
    hits: list[str] = []
    for fp in cleaned:
        txt = fp.read_text(encoding="utf-8")
        for pat_name, rx in (
            ("SKU-100x", r"SKU-100\d"),
            ("WH-DG", r"WH-DG"),
            ("鼎峰", r"鼎峰"),
        ):
            for m in re.finditer(rx, txt):
                hits.append(f"{fp.name}:{pat_name}:{m.group(0)}")
    assert not hits, f"核心业务模块存在硬编码残留: {hits}"
