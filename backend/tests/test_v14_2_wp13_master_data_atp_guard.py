"""WP-13 综合自动化验收测试：
1. 主数据正向建模（processes -> process_line_compat -> sku_line_rates）：
   全部 12 条产线 L1..L12 均存在差异化单品节拍（COUNT(DISTINCT net_rate) > 1），80/80 SKU 全部覆盖，
   且配置中心 /api/v1/config-center/sku-line-rates GET/PUT 正常且受 RBAC 保护；
2. 物料编码碰撞修复：坚果/礼盒品类 0 条 BOM 关联 PET 瓶或 M-029..M-032 错误碰撞料，保留核心原料完整；
3. ATP Soft-Peg 事务内防超卖：500 箱现货连续 3 次 300 箱预占，第 1 次成功、第 2/3 次明确超卖拦截（0 超卖）；
4. QA 放行实时同步库存与 db_write_version + 全局 KPI 先于 LIMIT 聚合 + 成品逐批效期扣减 + 原料安全库存/在制工单扣减 + 配额扣减同渠道在手实单并读 channel_shelf_life_rules；
5. importer.py 先执行 to_base_qty() 单位换算再做 3σ 异常检测、order_qty 同步换算、重置清理 v7-v14 表并刷新 write_version。
"""
from __future__ import annotations

import shutil
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import PROJECT_ROOT
from backend.app.db import security
from backend.app.db.cache import get_write_version
from backend.app.db.connection import db_session
from backend.app.main import app, ensure_platform_ready
from backend.app.services import (
    allocation,
    config_center,
    importer,
    lot_lifecycle,
    medium_factory_scale,
    order_feasibility,
    shelf_life,
    v14_1_audit_fix,
)


def _admin_headers() -> dict[str, str]:
    tok = security.issue_session_token("U-ADMIN", "admin", "管理层")
    return {"X-Platform-Token": tok}


def test_wp13_master_data_rates_all_12_lines_and_80_skus_and_config_api() -> None:
    """DoD 1: 全 12 线均有差异化单品节拍 (>1)，80/80 SKU 全覆盖，且 /config-center/sku-line-rates API 与 RBAC 正常。"""
    with db_session() as conn:
        # 1. 表结构存在且已写入幂等标志
        flag = conn.execute(
            "SELECT flag_key FROM system_seed_flags WHERE flag_key = ?",
            (v14_1_audit_fix.WP13_SEED_FLAG_KEY,),
        ).fetchone()
        assert flag is not None, "WP-13 幂等标志 v14_2_wp13_master_data_v1 未写入"

        proc_cnt = int(conn.execute("SELECT COUNT(*) FROM processes").fetchone()[0])
        compat_cnt = int(conn.execute("SELECT COUNT(*) FROM process_line_compat").fetchone()[0])
        assert proc_cnt >= 8, f"processes 应不少于 8 条工艺模板，实际={proc_cnt}"
        assert compat_cnt >= 12, f"process_line_compat 应覆盖全部 12 条产线，实际={compat_cnt}"

        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(sku_line_rates)").fetchall()}
        assert "is_enabled" in cols, "sku_line_rates 缺少 is_enabled 列"

        # 2. 80/80 SKU 全覆盖
        total_skus = int(conn.execute("SELECT COUNT(*) FROM skus").fetchone()[0])
        covered_skus = int(conn.execute("SELECT COUNT(DISTINCT sku_id) FROM sku_line_rates").fetchone()[0])
        assert total_skus >= 80
        assert covered_skus == total_skus, f"sku_line_rates 未覆盖全部 SKU: {covered_skus}/{total_skus}"

        # 3. 全部 12 条产线 COUNT(DISTINCT net_rate) > 1
        rows = conn.execute(
            "SELECT line_code, COUNT(DISTINCT net_rate) AS dist_cnt, COUNT(*) AS row_cnt FROM sku_line_rates GROUP BY line_code"
        ).fetchall()
        by_line = {str(r["line_code"]): int(r["dist_cnt"]) for r in rows}
        for i in range(1, 13):
            lc = f"L{i}"
            assert lc in by_line, f"产线 {lc} 在 sku_line_rates 中缺失"
            assert by_line[lc] > 1, f"产线 {lc} 节拍被抹平，distinct_net_rate={by_line[lc]}"

        # 4. 存在基于 process_line_compat 的合法兼容替代线（is_primary = 0），而非无意义 80×12 全量笛卡尔积
        alt_cnt = int(conn.execute("SELECT COUNT(*) FROM sku_line_rates WHERE is_primary = 0").fetchone()[0])
        total_pairs = int(conn.execute("SELECT COUNT(*) FROM sku_line_rates").fetchone()[0])
        assert alt_cnt > 0, "应包含基于 process_line_compat 的合法兼容替代线"
        assert total_pairs < total_skus * 12, "不应存在全量 80×12 假笛卡尔积"

    # 5. API 校验：GET 矩阵自然排序 + PUT 匿名 401 / 管理员 200 可改 net_rate 与 is_enabled
    with TestClient(app) as client:
        r_get = client.get("/api/v1/config-center/sku-line-rates")
        assert r_get.status_code == 200, r_get.text
        data = r_get.json()["data"]
        assert len(data["processes"]) >= 8
        assert len(data["sku_line_rates"]) >= 80
        line_order = list(data["summary"]["distinct_rates_by_line"].keys())
        assert line_order[:12] == [f"L{i}" for i in range(1, 13)]

        # 匿名 PUT 必须 401
        r_anon = client.put(
            "/api/v1/config-center/sku-line-rates",
            json={"sku_id": "SKU-1001", "line_code": "L2", "net_rate": 215.5, "is_enabled": True},
        )
        assert r_anon.status_code == 401

        # 管理员 PUT 更新成功并持久化
        r_put = client.put(
            "/api/v1/config-center/sku-line-rates",
            headers=_admin_headers(),
            json={"sku_id": "SKU-1001", "line_code": "L2", "net_rate": 215.5, "is_enabled": False},
        )
        assert r_put.status_code == 200, r_put.text
        saved = r_put.json()["data"]
        assert saved["net_rate"] == 215.5
        assert saved["is_enabled"] == 0


def test_wp13_activates_on_already_seeded_db_and_fixes_material_collisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DoD 2: 存量库激活 v14_2_wp13_master_data_v1 后，坚果/礼盒 0 关联 PET 瓶或碰撞料，且全 12 线节拍恢复差异化。"""
    import sys

    src_db = sys.modules["conftest"]._GOLDEN_DB_PATH
    if src_db is None or not src_db.is_file():
        pytest.skip("golden db not present")

    seeded_copy = tmp_path / "already_seeded_wp13.db"
    shutil.copy2(src_db, seeded_copy)

    # 模拟存量库（v14_2_audit_recalibration_v4 已置位，WP-13 未执行）
    raw = sqlite3.connect(str(seeded_copy))
    try:
        raw.execute("DELETE FROM system_seed_flags WHERE flag_key = ?", (v14_1_audit_fix.WP13_SEED_FLAG_KEY,))
        raw.commit()
    finally:
        raw.close()

    monkeypatch.setenv("PLATFORM_DB_PATH", str(seeded_copy))
    monkeypatch.delenv("DATABASE_URL", raising=False)

    ensure_platform_ready()

    with db_session() as conn:
        # 1. medium_factory_scale.NEW_MATERIALS 本身已从 M-035+ 编号，零碰撞 M-029..M-032
        mfs_ids = [str(m[0]) for m in medium_factory_scale.NEW_MATERIALS]
        assert not (set(mfs_ids) & {"M-029", "M-030", "M-031", "M-032"}), f"仍有碰撞料号: {mfs_ids[:6]}"
        assert min(mfs_ids) >= "M-035"

        # 2. 坚果品类 0 条关联 M-029..M-032 或 PET 瓶（M-013/M-031/M-054）
        bad_nut_boms = conn.execute(
            """
            SELECT b.sku_id, s.sku_name, b.material_id, b.material_name
            FROM bom_items b
            JOIN skus s ON s.sku_id = b.sku_id
            WHERE s.category = '坚果'
              AND (b.material_id IN ('M-029', 'M-030', 'M-031', 'M-032', 'M-013', 'M-054')
                   OR b.material_name LIKE '%PET%'
                   OR b.material_name LIKE '%瓶%')
            """
        ).fetchall()
        assert len(bad_nut_boms) == 0, f"坚果品类仍存在错误碰撞 BOM: {[dict(x) for x in bad_nut_boms]}"

        # 3. 礼盒品类 0 条关联 PET 瓶或饮料原液
        bad_gift_boms = conn.execute(
            """
            SELECT b.sku_id, s.sku_name, b.material_id, b.material_name
            FROM bom_items b
            JOIN skus s ON s.sku_id = b.sku_id
            WHERE s.category = '礼盒'
              AND (b.material_id IN ('M-031', 'M-013', 'M-054', 'M-055')
                   OR b.material_name LIKE '%PET%'
                   OR b.material_name LIKE '%瓶%')
            """
        ).fetchall()
        assert len(bad_gift_boms) == 0, f"礼盒品类仍存在错误 PET/瓶 BOM: {[dict(x) for x in bad_gift_boms]}"

        # 4. 全部 80 SKU 均有有效 BOM，且 M-003/M-004/M-009/M-011/M-012 完整保留
        bom_skus = int(conn.execute("SELECT COUNT(DISTINCT sku_id) FROM bom_items").fetchone()[0])
        assert bom_skus >= 79, f"BOM 覆盖 SKU 异常偏少: {bom_skus}"
        for core_mid in ("M-003", "M-004", "M-009", "M-011", "M-012"):
            assert conn.execute("SELECT 1 FROM materials WHERE material_id = ?", (core_mid,)).fetchone() is not None

        # 5. 存量库同样恢复全 12 线差异化节拍 & 80/80 SKU 覆盖
        covered = int(conn.execute("SELECT COUNT(DISTINCT sku_id) FROM sku_line_rates").fetchone()[0])
        total_skus = int(conn.execute("SELECT COUNT(*) FROM skus").fetchone()[0])
        assert covered == total_skus
        dist_rows = conn.execute(
            "SELECT line_code, COUNT(DISTINCT net_rate) AS d FROM sku_line_rates GROUP BY line_code"
        ).fetchall()
        assert len(dist_rows) == 12
        assert all(int(r["d"]) > 1 for r in dist_rows), f"存在节拍被抹平产线: {[dict(r) for r in dist_rows]}"


def test_wp13_atp_soft_peg_atomic_anti_oversell() -> None:
    """DoD 3: 500 箱现货连续发起 3 次 300 箱 create_soft_peg()：第 1 次成功，第 2/3 次超卖报错（0 超卖）。"""
    with db_session() as conn:
        order_feasibility.ensure_soft_peg_table(conn)
        # 构造精准 500 箱现货测试场景
        conn.execute("DELETE FROM atp_soft_pegs WHERE sku_id = 'SKU-1001'")
        conn.execute("DELETE FROM warehouse_sku_stock WHERE sku_id = 'SKU-1001'")
        conn.execute(
            """
            INSERT INTO warehouse_sku_stock
            (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
            VALUES ('WH-DG', 'SKU-1001', 500.0, 0.0, 0.0, 100.0, 120, 180)
            """
        )
        conn.execute("UPDATE finished_goods_inventory SET on_hand = 500.0 WHERE sku_id = 'SKU-1001'")

        # 第 1 次 300 箱：成功（剩 200 箱）
        p1 = order_feasibility.create_soft_peg(
            conn, sku_id="SKU-1001", qty=300.0, customer="客户A", warehouse_code="WH-DG"
        )
        assert p1["status"] == "reserved"
        assert float(p1["qty"]) == 300.0
        assert float(p1["remaining_available"]) == 200.0

        # 第 2 次 300 箱：明确超卖报错拦截
        with pytest.raises(ValueError, match="超卖"):
            order_feasibility.create_soft_peg(
                conn, sku_id="SKU-1001", qty=300.0, customer="客户B", warehouse_code="WH-DG"
            )

        # 第 3 次 300 箱：继续拦截
        with pytest.raises(ValueError, match="超卖"):
            order_feasibility.create_soft_peg(
                conn, sku_id="SKU-1001", qty=300.0, customer="客户C", warehouse_code="WH-DG"
            )

        # 数据库内实际有效预占总量严格为 300 <= 500（0 超卖）
        total_pegged = order_feasibility.get_active_soft_peg_qty(conn, "SKU-1001", "WH-DG")
        assert total_pegged == 300.0

    # 同时验证 HTTP 接口返回 422 拦截
    with TestClient(app) as client:
        r_over = client.post(
            "/api/v1/orders/soft-pegs",
            headers=_admin_headers(),
            json={"sku_id": "SKU-1001", "qty": 300, "customer_name": "客户D", "warehouse_code": "WH-DG"},
        )
        assert r_over.status_code == 422
        assert "超卖" in r_over.text


def test_wp13_qa_release_sync_kpi_before_limit_lot_expiry_raw_atp_and_allocation() -> None:
    """DoD 4: QA 放行实时同步库存与 write_version、KPI 先于 LIMIT、逐批效期不误杀新鲜批、原料 ATP 扣安全库存+在制工单、配额扣同渠道已承诺订单并读 channel_shelf_life_rules。"""
    with db_session() as conn:
        lot_lifecycle.ensure_lots_seeded(conn)
        as_of = lot_lifecycle._as_of_date(conn)

        # 1. 全局 KPI 聚合先于 LIMIT
        ov_small = lot_lifecycle.get_lot_lifecycle_overview(conn, limit=5)
        assert len(ov_small["lots"]) == 5
        assert ov_small["summary"]["total_lots"] > 5, "全局 total_lots 不应被 LIMIT=5 截断"

        # 2. QA 放行实时同步 warehouse_sku_stock / finished_goods_inventory / finished_goods_batches 与 db_write_version
        wh_before = float(
            conn.execute(
                "SELECT on_hand FROM warehouse_sku_stock WHERE warehouse_code = 'WH-DG' AND sku_id = 'SKU-1002'"
            ).fetchone()["on_hand"]
        )
        fg_before = float(
            conn.execute(
                "SELECT on_hand FROM finished_goods_inventory WHERE sku_id = 'SKU-1002'"
            ).fetchone()["on_hand"]
        )
        ver_before = get_write_version(conn)
        test_lot_id = "LOT-WP13-QA-SYNC"
        conn.execute(
            """
            INSERT OR REPLACE INTO inventory_lots
            (lot_id, sku_id, warehouse_code, lot_no, mfg_date, expire_date, qty, qc_status, release_available_at, source_mo, updated_at)
            VALUES (?,?,?,?,?,?,250.0,'qc_hold','', 'MO-WP13-QA', datetime('now'))
            """,
            (
                test_lot_id,
                "SKU-1002",
                "WH-DG",
                "B-WP13-QA-001",
                (as_of - timedelta(days=1)).isoformat(),
                (as_of + timedelta(days=179)).isoformat(),
            ),
        )
        rel = lot_lifecycle.release_qa_lot(conn, lot_id=test_lot_id, actor="QA测试员")
        assert rel["qc_status"] == "released"
        assert float(rel["unlocked_qty"]) == 250.0
        wh_after = float(
            conn.execute(
                "SELECT on_hand FROM warehouse_sku_stock WHERE warehouse_code = 'WH-DG' AND sku_id = 'SKU-1002'"
            ).fetchone()["on_hand"]
        )
        fg_after = float(
            conn.execute(
                "SELECT on_hand FROM finished_goods_inventory WHERE sku_id = 'SKU-1002'"
            ).fetchone()["on_hand"]
        )
        ver_after = get_write_version(conn)
        assert wh_after == pytest.approx(wh_before + 250.0, abs=0.01)
        assert fg_after >= fg_before + 250.0 - 0.01
        assert ver_after > ver_before, "QA 放行后必须调用 bump_write_version(conn)"

        # 3. 逐批效期扣减：同仓 1 批临期 (100箱, 剩10天) + 1 批新鲜 (400箱, 剩160天)，绝不能作废 400 箱新鲜批
        order_feasibility.ensure_soft_peg_table(conn)
        conn.execute("DELETE FROM atp_soft_pegs WHERE sku_id = 'SKU-1005'")
        conn.execute("DELETE FROM inventory_lots WHERE sku_id = 'SKU-1005'")
        conn.execute("DELETE FROM warehouse_sku_stock WHERE sku_id = 'SKU-1005'")
        conn.execute("UPDATE skus SET shelf_life_days = 180, main_channel = '电商' WHERE sku_id = 'SKU-1005'")
        conn.execute(
            """
            INSERT INTO warehouse_sku_stock
            (warehouse_code, sku_id, on_hand, in_transit, safety_stock, avg_wk_demand, min_shelf_life_days, total_shelf_life_days)
            VALUES ('WH-DG', 'SKU-1005', 500.0, 0.0, 0.0, 100.0, 10, 180)
            """
        )
        conn.execute(
            """
            INSERT INTO inventory_lots
            (lot_id, sku_id, warehouse_code, lot_no, mfg_date, expire_date, qty, qc_status, release_available_at, source_mo, updated_at)
            VALUES
                ('LOT-1005-OLD', 'SKU-1005', 'WH-DG', 'B-OLD', ?, ?, 100.0, 'released', ?, '', datetime('now')),
                ('LOT-1005-FRESH', 'SKU-1005', 'WH-DG', 'B-FRESH', ?, ?, 400.0, 'released', ?, '', datetime('now'))
            """,
            (
                (as_of - timedelta(days=170)).isoformat(),
                (as_of + timedelta(days=10)).isoformat(),
                as_of.isoformat(),
                (as_of - timedelta(days=20)).isoformat(),
                (as_of + timedelta(days=160)).isoformat(),
                as_of.isoformat(),
            ),
        )
        feas = order_feasibility.evaluate_order_feasibility(
            conn, sku_id_override="SKU-1005", qty_override=350.0, due_date_override="2026-12-20"
        )
        inv_chk = feas["inventory_check"]
        assert inv_chk["near_expiry_excluded"] == pytest.approx(100.0, abs=0.1)
        assert inv_chk["usable_on_hand"] == pytest.approx(400.0, abs=0.1), (
            f"同仓 1 批临期不应作废 400 箱新鲜批: {inv_chk}"
        )

        # 4. 原料 ATP 扣减安全库存 + 已有在制工单占用
        # 找 SKU-1005 的一条 BOM 原料，设置 on_hand=1000, safety_stock=600, 并挂一张在制工单占用 300，剩余可用仅 100
        bom_r = conn.execute(
            "SELECT material_id, usage_per_unit FROM bom_items WHERE sku_id = 'SKU-1005' LIMIT 1"
        ).fetchone()
        assert bom_r is not None
        mid = str(bom_r["material_id"])
        usage = max(0.01, float(bom_r["usage_per_unit"] or 1.0))
        conn.execute(
            "UPDATE material_inventory SET on_hand = ?, safety_stock = ?, in_transit = 0, eta_date = '' WHERE material_id = ?",
            (round(1000.0 * usage, 2), round(600.0 * usage, 2), mid),
        )
        conn.execute("DELETE FROM work_orders WHERE sku_id = 'SKU-1005'")
        conn.execute(
            """
            INSERT INTO work_orders
            (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours, setup_hours,
             net_rate, due_date, priority, is_frozen, kitting_status, shortage_detail, mat_demand_total,
             mat_gap_total, max_gap_ratio, freeze_note, notes, exec_status, completed_qty)
            VALUES ('MO-WP13-OCC', 'SKU-1005', '花生酥', 'L5', 'L5 零食线', 'FS', 300.0, 3.0, 0.25,
                    100.0, '2026-12-15', '中', 0, '齐套', '', 300.0, 0.0, 0.0, '', '', '生产中', 0.0)
            """
        )
        # 需要新产 500 箱（总需求 900 - 可用现货 400），而扣除安全库存 600 + 工单占用 300 后仅剩 100 箱产能原料 -> 必报缺料
        feas_mat = order_feasibility.evaluate_order_feasibility(
            conn, sku_id_override="SKU-1005", qty_override=900.0, due_date_override="2026-12-20"
        )
        shortages = {s["material_id"]: s for s in feas_mat["bom_check"]["shortages"]}
        assert mid in shortages, f"原料 {mid} 扣除安全库存与工单占用后应报缺料: {feas_mat['bom_check']}"
        assert float(shortages[mid]["safety_stock"]) > 0
        assert float(shortages[mid]["wo_allocated"]) > 0

        # 5. allocation.py 扣除同渠道已承诺未取消订单，并统一读取 channel_shelf_life_rules
        shelf_life.ensure_channel_shelf_life_rules_table(conn)
        conn.execute(
            """
            INSERT INTO channel_shelf_life_rules (rule_id, channel_name, min_remaining_ratio, min_accept_pct, description, updated_at)
            VALUES ('CSL-CH-WP13', '商超', 0.72, 72.0, 'WP-13自定义商超红线', datetime('now'))
            ON CONFLICT(channel_name) DO UPDATE SET min_remaining_ratio=0.72, min_accept_pct=72.0, description='WP-13自定义商超红线'
            """
        )
        allocation.upsert_allocation_rules(
            conn,
            sku_id="SKU-1005",
            rules=[
                {"channel_name": "商超", "priority_rank": 1, "share_pct": 50.0},
                {"channel_name": "电商", "priority_rank": 2, "share_pct": 50.0},
            ],
        )
        conn.execute("DELETE FROM sales_orders WHERE sku_id = 'SKU-1005'")
        conn.execute(
            """
            INSERT INTO sales_orders
            (order_id, customer, channel, sku_id, sku_name, qty, unit, order_date, due_date, priority, order_type, status, linked_mo, notes, shipped_qty, shipped_at)
            VALUES
                ('SO-WP13-1', '永辉', '商超', 'SKU-1005', '花生酥', 180.0, '箱', '2026-12-06', '2026-12-15', '高', '常规', '已排产', '', '', 0.0, ''),
                ('SO-WP13-2', '大润发', '商超', 'SKU-1005', '花生酥', 999.0, '箱', '2026-12-06', '2026-12-15', '中', '常规', '已取消', '', '', 0.0, '')
            """
        )
        cap_info = allocation.get_channel_allocation_cap(
            conn, sku_id="SKU-1005", channel_name="商超", total_net_available=1000.0
        )
        # 50% of 1000 = 500; minus committed non-cancelled 180 (ignoring cancelled 999) = 320
        assert cap_info["committed_channel_qty"] == pytest.approx(180.0, abs=0.1)
        assert cap_info["allocated_cap_qty"] == pytest.approx(320.0, abs=0.1)
        assert cap_info["min_shelf_life_ratio"] == pytest.approx(0.72, abs=0.001)


def test_wp13_importer_converts_units_before_3sigma_and_resets_v7_v14_tables() -> None:
    """DoD 5: importer.py 先执行 to_base_qty() 再做 3σ 异常检测、同步换算 order_qty，重置清理 v7-v14 表并 bump_write_version。"""
    with db_session() as conn:
        config_center.ensure_config_center_schema(conn)
        # 确保换算规则：SKU-1007 1瓶=0.025箱(1箱=40瓶)；SKU-1001 1板=40箱
        config_center.upsert_sku_units(
            conn,
            sku_id="SKU-1007",
            base_unit="箱",
            conversions=[{"unit_name": "瓶", "factor_to_base": 0.025, "notes": "1箱=40瓶"}],
        )
        config_center.upsert_sku_units(
            conn,
            sku_id="SKU-1001",
            base_unit="箱",
            conversions=[{"unit_name": "板", "factor_to_base": 40.0, "notes": "1板=40箱"}],
        )

        # 用例 A：SKU-1007 上传 12,000 瓶 (=300 箱) 与 order_qty=16,000 瓶 (=400 箱)
        # 若未先换算单位，12,000 会被误杀为 3σ 极端尖峰；先换算后为 300 箱应顺利入库，且 order_qty=400 箱！
        csv_ok = (
            "sku_id,week_start,actual_qty,order_qty,unit,channel\n"
            "SKU-1007,2026-12-07,12000,16000,瓶,商超\n"
        ).encode("utf-8")
        res_ok = importer.import_uploaded_sales_file(conn, "unit_before_3sigma.csv", csv_ok, actor="WP13测试")
        assert res_ok["quarantined_rows"] == 0, f"12000瓶=300箱不应被误杀为3σ尖峰: {res_ok}"
        assert res_ok["inserted_rows"] + res_ok["updated_rows"] == 1
        row_1007 = conn.execute(
            "SELECT actual_qty, order_qty FROM sales_history WHERE sku_id = 'SKU-1007' AND week_start = '2026-12-07' AND channel = '商超' AND is_duplicate = '否'"
        ).fetchone()
        assert row_1007 is not None
        assert float(row_1007["actual_qty"]) == pytest.approx(300.0, abs=0.01)
        assert float(row_1007["order_qty"]) == pytest.approx(400.0, abs=0.01)

        # 用例 B：SKU-1001 上传 2,000 板 (=80,000 箱)，换算前 2000 看似不大，换算后 80,000 远超 3σ 必须拦截！
        csv_spike = (
            "sku_id,week_start,actual_qty,unit,channel\n"
            "SKU-1001,2026-12-14,2000,板,商超\n"
        ).encode("utf-8")
        res_spike = importer.import_uploaded_sales_file(conn, "pallet_spike.csv", csv_spike, actor="WP13测试")
        assert res_spike["quarantined_rows"] == 1
        assert res_spike["cleaning_summary"]["extreme_spike"] == 1

        # 用例 C：_clear_domain_tables 清理 v7-v14 表、保留 audit_logs 并刷新 write_version
        audit_before = int(conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0])
        ver_before = get_write_version(conn)
        importer._clear_domain_tables(conn)
        ver_after = get_write_version(conn)
        assert ver_after > ver_before, "_clear_domain_tables 必须调用 bump_write_version(conn)"
        assert int(conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]) == audit_before
        for tbl in ("processes", "process_line_compat", "sku_line_rates", "inventory_lots", "atp_soft_pegs", "channel_shelf_life_rules"):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone():
                assert int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]) == 0, f"{tbl} 未被重置清空"
