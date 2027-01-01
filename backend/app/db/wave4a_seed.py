"""Wave 4A (M1/M2/M5/M6/M7/M13/M14) 幂等演示账套初始化服务。

严守跨方言规范，兼容 SQLite 与 PostgreSQL 幂等写入。
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Any

from backend.app.db.migrations import ensure_v16_wave4a_modeling_schema
from backend.app.db.seed_state import assert_demo_seed_allowed

FAMILY_SPECS: dict[str, tuple[str, str, str, str, str]] = {
    # category -> (family_id, family_name, parent_recipe_id, default_allergen, family_color)
    "糖果": ("FAM-CANDY", "软糖与硬糖家族", "RCP-CANDY-BASE", "无过敏原", "#ec4899"),
    "糕点": ("FAM-PASTRY", "烘焙糕点家族", "RCP-PASTRY-BASE", "麸质", "#f59e0b"),
    "饮料": ("FAM-BEV", "饮品灌装家族", "RCP-BEV-BASE", "乳制品", "#0ea5e9"),
    "礼盒": ("FAM-GIFT", "节庆礼盒家族", "RCP-GIFT-MIX", "坚果", "#8b5cf6"),
    "零食": ("FAM-SNACK", "休闲膨化零食族", "RCP-SNACK-BASE", "麸质", "#10b981"),
    "坚果": ("FAM-NUTS", "每日坚果烘烤族", "RCP-NUTS-BASE", "坚果", "#d97706"),
    "冲调": ("FAM-INSTANT", "冲调谷物饮族", "RCP-INSTANT-BASE", "乳制品", "#6366f1"),
    "轻食": ("FAM-LIGHT", "轻食代餐棒族", "RCP-LIGHT-BASE", "麸质", "#14b8a6"),
}

ALLERGEN_RANK: dict[str, int] = {
    "无过敏原": 0,
    "麸质": 1,
    "乳制品": 2,
    "坚果": 3,
}

LINE_OEE_PRESETS: dict[str, tuple[float, float, float]] = {
    "L1": (0.89, 0.93, 0.985),
    "L2": (0.88, 0.91, 0.982),
    "L3": (0.90, 0.94, 0.990),
    "L4": (0.85, 0.90, 0.980),
    "L5": (0.88, 0.92, 0.986),
    "L6": (0.87, 0.91, 0.984),
    "L7": (0.89, 0.93, 0.988),
    "L8": (0.86, 0.92, 0.985),
    "L9": (0.90, 0.93, 0.990),
    "L10": (0.87, 0.90, 0.982),
    "L11": (0.88, 0.91, 0.985),
    "L12": (0.86, 0.90, 0.980),
}


def _infer_flavor_and_pack(sku_name: str, category: str) -> tuple[str, str, str]:
    name = str(sku_name or "")
    pack = "标准装"
    for token in ("5kg", "1.5kg", "1kg", "500g", "500ml", "480g", "330ml", "320g", "260g", "200g", "150g", "6枚", "12瓶", "礼盒"):
        if token in name:
            pack = token
            break
    flavor = "原味"
    for flv in ("果汁", "爆浆酸奶", "黑糖姜枣", "陈皮山楂", "乳酸菌", "冰糖雪梨", "青梅绿茶", "巧克力", "凤梨", "酥心", "沙琪玛", "海苔", "蜂蜜", "坚果", "抹茶", "芝士"):
        if flv in name:
            flavor = flv
            break
    allergen = FAMILY_SPECS.get(category, ("FAM-STD", "通用族", "RCP-STD", "无过敏原", "#64748b"))[3]
    if any(k in name for k in ("酸奶", "乳酸菌", "芝士", "奶")):
        allergen = "乳制品"
    elif any(k in name for k in ("坚果", "核桃", "巴旦木", "开心果", "酥心")):
        allergen = "坚果"
    elif any(k in name for k in ("软糖", "雪梨", "绿茶", "果汁", "山楂")):
        allergen = "无过敏原"
    return flavor, pack, allergen


def ensure_wave4a_demo_seeded(conn: sqlite3.Connection) -> None:
    """幂等写入 Wave 4A 演示数据（确保 M1/M2/M5/M6/M7/M13/M14 每项均有真实可点开记录）。"""
    assert_demo_seed_allowed("wave4a_seed.ensure_wave4a_demo_seeded")
    ensure_v16_wave4a_modeling_schema(conn)
    now_iso = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 1. M1: 产品族/变体同源 & M13: SKU 级 MOQ/整箱倍数
    missing_fam = conn.execute(
        "SELECT COUNT(*) FROM skus WHERE COALESCE(family_id, '') = ''"
    ).fetchone()[0]
    if missing_fam > 0:
        rows = conn.execute("SELECT sku_id, sku_name, category, carton_qty FROM skus").fetchall()
        for r in rows:
            cat = str(r["category"] or "零食")
            fam_id, fam_name, rcp_id, _, _ = FAMILY_SPECS.get(
                cat, ("FAM-OTHER", f"{cat}产品族", f"RCP-{cat}", "无过敏原", "#64748b")
            )
            flavor, pack, allergen = _infer_flavor_and_pack(str(r["sku_name"] or ""), cat)
            carton = max(1, int(float(r["carton_qty"] or 12)))
            moq = 200.0 if cat in ("礼盒", "坚果") else 100.0
            mult = float(min(carton, 20)) if carton >= 10 else 10.0
            conn.execute(
                """
                UPDATE skus
                SET family_id = ?, family_name = ?, flavor_attr = ?, pack_spec = ?,
                    allergen_tag = ?, parent_recipe_id = ?, moq_qty = ?, order_multiple_qty = ?
                WHERE sku_id = ?
                """,
                (fam_id, fam_name, flavor, pack, allergen, rcp_id, moq, mult, str(r["sku_id"])),
            )

    if conn.execute("SELECT COUNT(*) FROM sku_repack_transfers").fetchone()[0] == 0:
        conn.execute(
            """
            INSERT INTO sku_repack_transfers
            (transfer_id, family_id, from_sku_id, to_sku_id, qty, repack_loss_pct, received_qty, reason, actor, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "RPK-202612-001", "FAM-CANDY", "SKU-1012", "SKU-1004",
                120.0, 2.0, 117.6, "同母配方散装转 200g 零售袋应急补货", "计划主管", now_iso,
            ),
        )

    # 2. M2: 半成品库存账 + 可排产前道工单
    if conn.execute("SELECT COUNT(*) FROM sfg_inventory").fetchone()[0] == 0:
        sfg_rows = [
            ("SFG-CANDY-BASE", "糖果熬煮凝胶通用基料（半成品）", "L1", "DG", 1850.0, 420.0, 600.0, "kg", now_iso),
            ("SFG-PASTRY-BASE", "糕点烘焙成型通用基料（半成品）", "L2", "DG", 2400.0, 650.0, 800.0, "kg", now_iso),
            ("SFG-BEV-BASE", "饮品灌装杀菌通用基料（半成品）", "L6", "FS", 3100.0, 900.0, 1000.0, "kg", now_iso),
        ]
        for row in sfg_rows:
            conn.execute(
                """
                INSERT INTO sfg_inventory
                (semi_sku_id, semi_sku_name, upstream_line_code, factory_code,
                 on_hand_qty, reserved_qty, safety_stock_qty, unit, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(semi_sku_id) DO NOTHING
                """,
                row,
            )

    # Ensure all SFGs exist in skus (satisfying SCHEMA_GUARD work_orders.sku_id -> skus.sku_id)
    for sid, sname, uline, fac, *_ in [
        ("SFG-CANDY-BASE", "糖果熬煮凝胶通用基料（半成品）", "L1", "DG"),
        ("SFG-PASTRY-BASE", "糕点烘焙成型通用基料（半成品）", "L2", "DG"),
        ("SFG-BEV-BASE", "饮品灌装杀菌通用基料（半成品）", "L6", "FS"),
    ]:
        conn.execute(
            """
            INSERT INTO skus
            (sku_id, sku_name, brand, category, main_line, factory_code, unit, status, item_type,
             family_id, family_name, allergen_tag, parent_recipe_id, moq_qty, order_multiple_qty)
            VALUES (?, ?, '鼎峰', '半成品', ?, ?, 'kg', 'active', 'SFG', ?, ?, '无过敏原', ?, 100, 10)
            ON CONFLICT(sku_id) DO UPDATE SET main_line = excluded.main_line
            """,
            (sid, sname, uline, fac, f"FAM-{sid}", sname, sid),
        )

    # Ensure at least 3 schedulable upstream SFG work orders exist (order_level = 1)
    sfg_mo_cnt = conn.execute("SELECT COUNT(*) FROM work_orders WHERE CAST(COALESCE(order_level, '') AS TEXT) IN ('1', 'L1') OR mo_id LIKE 'MO-SFG-%'").fetchone()[0]
    if sfg_mo_cnt < 3:
        sfg_mos = [
            ("MO-SFG-2612-01", "SFG-CANDY-BASE", "糖果熬煮凝胶通用基料（半成品）", "L1", "L1 糖果线", "DG", 1200.0, 2.0, 0.5, 600.0, "2026-12-16", "中", 0, "前道熬煮基料工单"),
            ("MO-SFG-2612-02", "SFG-PASTRY-BASE", "糕点烘焙成型通用基料（半成品）", "L2", "L2 糕点线", "DG", 1600.0, 2.5, 0.5, 640.0, "2026-12-16", "中", 0, "前道烘焙面团基料工单"),
            ("MO-SFG-2612-03", "SFG-BEV-BASE", "饮品灌装杀菌通用基料（半成品）", "L6", "L6 饮品辅线", "FS", 2200.0, 2.0, 0.5, 1100.0, "2026-12-16", "中", 0, "前道调配杀菌基料工单"),
        ]
        for mo in sfg_mos:
            conn.execute(
                """
                INSERT INTO work_orders
                (mo_id, sku_id, sku_name, line_code, line_name, factory_code, plan_qty, plan_hours,
                 setup_hours, net_rate, due_date, priority, is_frozen, stage_label, order_level, kitting_status, bom_version_locked)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, '齐套', 'V1.0')
                ON CONFLICT(mo_id) DO NOTHING
                """,
                mo,
            )

    # 3. M5: 族间/族内换线矩阵 + 过敏原顺序 + 共享 CIP 站
    co_typed = conn.execute(
        "SELECT COUNT(*) FROM sku_changeover_matrix WHERE changeover_type IN ('intra_family', 'allergen_cip')"
    ).fetchone()[0]
    if co_typed == 0:
        matrix_seed = [
            ("L1", "FAM-CANDY:同族换包装", "FAM-CANDY:同族换包装", 15, 0, "intra_family", 0, 0, "", "同母配方换袋/换克重，免洗快速切换"),
            ("L1", "FAM-CANDY:无过敏原", "FAM-CANDY:乳制品", 25, 0, "intra_family", 0, 2, "", "过敏原升序（无→乳），仅常规吹扫免大洗"),
            ("L1", "FAM-CANDY:乳制品", "FAM-CANDY:无过敏原", 90, 1, "allergen_cip", 2, 0, "CIP-STATION-1", "过敏原降序（乳→无），强制占用共享 CIP 站全洗"),
            ("L2", "FAM-PASTRY:麸质", "FAM-PASTRY:坚果", 35, 0, "intra_family", 1, 3, "", "同族升序（麸质→坚果），缩短换模清洗"),
            ("L2", "FAM-PASTRY:坚果", "FAM-PASTRY:麸质", 95, 1, "allergen_cip", 3, 1, "CIP-STATION-1", "坚果降序转普通糕点，触发共享 CIP 站排队深度清洗"),
            ("L3", "FAM-BEV:无过敏原", "FAM-BEV:乳制品", 30, 0, "intra_family", 0, 2, "", "茶饮转乳饮升序切换"),
            ("L3", "FAM-BEV:乳制品", "FAM-BEV:无过敏原", 85, 1, "allergen_cip", 2, 0, "CIP-STATION-1", "乳饮转茶饮降序，必须走共享 CIP 站碱酸循环洗"),
            ("ALL", "跨产品族切换", "跨产品族切换", 55, 1, "inter_family", 1, 1, "CIP-STATION-1", "跨族换产标准换线 + 共享 CIP 清洗"),
        ]
        for lc, ftag, ttag, dur, cip, ctype, r_from, r_to, st_id, note in matrix_seed:
            conn.execute(
                """
                INSERT INTO sku_changeover_matrix
                (line_code, from_tag, to_tag, duration_min, needs_cip, changeover_type,
                 allergen_from_rank, allergen_to_rank, cip_station_id, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (lc, ftag, ttag, dur, cip, ctype, r_from, r_to, st_id, note),
            )

    # 4. M6: OEE 三率（时间/性能/良品）
    for lc, (av, pf, ql) in LINE_OEE_PRESETS.items():
        conn.execute(
            """
            UPDATE production_lines
            SET oee_availability = COALESCE(NULLIF(oee_availability, 0), ?),
                oee_performance = COALESCE(NULLIF(oee_performance, 0), ?),
                oee_quality = COALESCE(NULLIF(oee_quality, 0), ?)
            WHERE line_code = ?
            """,
            (av, pf, ql, lc),
        )

    # 5. M7: 临期分池处置单示例
    if conn.execute("SELECT COUNT(*) FROM near_expiry_disposal_orders").fetchone()[0] == 0:
        sample_batches = conn.execute(
            """
            SELECT batch_no, sku_id, sku_name, remaining_qty, expiry_date, total_shelf_life_days
            FROM finished_goods_batches
            WHERE remaining_qty > 0
            ORDER BY expiry_date ASC
            LIMIT 3
            """
        ).fetchall()
        pools = [
            ("DSP-202612-001", "折扣特卖池", 35.0, "剩余效期低于商超 67% 允收红线，转临期折扣渠道清仓"),
            ("DSP-202612-002", "员工内购池", 50.0, "临近 1/3 效期预警线，定向开放园区内购快速回笼现金"),
            ("DSP-202612-003", "公益捐赠池", 100.0, "距到期不足 15 天，公益捐赠并核销税前抵扣"),
        ]
        for idx, b in enumerate(sample_batches):
            did, pool, disc, note = pools[idx]
            qty = min(60.0, round(float(b["remaining_qty"] or 30.0) * 0.2, 1))
            recovered = round(qty * 48.0 * (1.0 - disc / 100.0), 2)
            conn.execute(
                """
                INSERT INTO near_expiry_disposal_orders
                (disposal_id, batch_no, sku_id, sku_name, qty, remaining_days, remaining_ratio_pct,
                 pool_type, discount_pct, recovered_yuan, status, notes, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '已落账', ?, '质量与库存主管', ?)
                ON CONFLICT(disposal_id) DO NOTHING
                """,
                (did, str(b["batch_no"]), str(b["sku_id"]), str(b["sku_name"]), qty, 18 + idx * 9, 28.5 + idx * 7.0, pool, disc, recovered, note, now_iso),
            )

    # 6. M13: 客户主数据 + 多行 PO 头行 + 分批交付
    if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0:
        cust_rows = [
            ("CUST-YH", "永辉超市", "商超KA", "S级战略", 3500000.0, 45, 1, now_iso),
            ("CUST-RT", "大润发", "商超KA", "S级战略", 3200000.0, 45, 1, now_iso),
            ("CUST-SAM", "山姆会员店", "会员仓储", "S级战略", 5000000.0, 30, 1, now_iso),
            ("CUST-HM", "盒马鲜生", "新零售", "A级核心", 2200000.0, 30, 1, now_iso),
            ("CUST-WM", "沃尔玛", "商超KA", "A级核心", 2800000.0, 60, 1, now_iso),
            ("CUST-JD", "京东自营", "电商自营", "S级战略", 4200000.0, 30, 1, now_iso),
            ("CUST-TM", "天猫超市", "电商自营", "A级核心", 3800000.0, 30, 1, now_iso),
            ("CUST-MYJ", "美宜佳", "便利店连锁", "B级成长", 1200000.0, 30, 1, now_iso),
        ]
        for r in cust_rows:
            conn.execute(
                """
                INSERT INTO customers
                (customer_code, customer_name, channel, tier, credit_limit_yuan, payment_terms_days, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(customer_code) DO NOTHING
                """,
                r,
            )

    if conn.execute("SELECT COUNT(*) FROM sales_order_headers").fetchone()[0] == 0:
        headers = [
            ("PO-202612-001", "CUST-YH", "永辉超市", "商超KA", "2026-12-04", "2026-12-12", "高", "部分交付", "华南大区元旦备货多行合并订单", "客服主管", now_iso),
            ("PO-202612-002", "CUST-SAM", "山姆会员店", "会员仓储", "2026-12-05", "2026-12-14", "高", "已确认", "会员店定制效期≥75%多行订单", "大客户经理", now_iso),
            ("PO-202612-003", "CUST-RT", "大润发", "商超KA", "2026-12-06", "2026-12-15", "中", "已确认", "华东仓常规补货多行订单", "客服专员", now_iso),
        ]
        for h in headers:
            conn.execute(
                """
                INSERT INTO sales_order_headers
                (header_id, customer_code, customer_name, channel, order_date, due_date, priority, status, notes, actor, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(header_id) DO NOTHING
                """,
                h,
            )
        # Link existing sales_orders rows to these headers so multi-line POs immediately show real lines
        existing_sos = conn.execute("SELECT order_id, customer, qty, due_date FROM sales_orders ORDER BY due_date ASC LIMIT 9").fetchall()
        for idx, so in enumerate(existing_sos):
            hid = headers[idx % len(headers)][0]
            shipped = round(float(so["qty"] or 0) * 0.5, 1) if idx < 2 else 0.0
            conn.execute(
                "UPDATE sales_orders SET header_id = ?, shipped_qty = ? WHERE order_id = ?",
                (hid, shipped, str(so["order_id"])),
            )
            if idx < 3:
                q_total = float(so["qty"] or 200.0)
                q1 = round(q_total * 0.5, 1)
                q2 = round(q_total - q1, 1)
                conn.execute(
                    """
                    INSERT INTO sales_order_deliveries
                    (delivery_id, order_id, header_id, batch_seq, planned_date, planned_qty, shipped_qty, status, notes, created_at)
                    VALUES (?, ?, ?, 1, ?, ?, ?, ?, '首批齐套直发', ?)
                    ON CONFLICT(delivery_id) DO NOTHING
                    """,
                    (f"DLV-{so['order_id']}-1", str(so["order_id"]), hid, str(so["due_date"]), q1, q1 if idx < 2 else 0.0, "已发运" if idx < 2 else "待发运", now_iso),
                )
                conn.execute(
                    """
                    INSERT INTO sales_order_deliveries
                    (delivery_id, order_id, header_id, batch_seq, planned_date, planned_qty, shipped_qty, status, notes, created_at)
                    VALUES (?, ?, ?, 2, ?, ?, 0, '待发运', '第二批尾货补发', ?)
                    ON CONFLICT(delivery_id) DO NOTHING
                    """,
                    (f"DLV-{so['order_id']}-2", str(so["order_id"]), hid, str(so["due_date"]), q2, now_iso),
                )

    # 7. M14: BOM 版本生效日（在制指向旧版）+ 批次谱系 + 客户指定批锁定
    if conn.execute("SELECT COUNT(*) FROM bom_versions").fetchone()[0] == 0:
        base_bom = conn.execute(
            "SELECT sku_id, sku_name, material_id, material_name, unit, usage_per_unit, scrap_rate FROM bom_items WHERE sku_id = 'SKU-1004'"
        ).fetchall()
        for b in base_bom:
            conn.execute(
                """
                INSERT INTO bom_versions
                (sku_id, sku_name, bom_version, effective_from, effective_to, material_id, material_name,
                 usage_per_unit, unit, scrap_rate, notes, created_at)
                VALUES (?, ?, 'V1.0', '2026-01-01', '2026-12-10', ?, ?, ?, ?, ?, 'V1.0 经典配方（冻结/在制工单锁定）', ?)
                """,
                (str(b["sku_id"]), str(b["sku_name"]), str(b["material_id"]), str(b["material_name"]),
                 round(float(b["usage_per_unit"] or 0.1), 4), str(b["unit"]), float(b["scrap_rate"] or 0.02), now_iso),
            )
            conn.execute(
                """
                INSERT INTO bom_versions
                (sku_id, sku_name, bom_version, effective_from, effective_to, material_id, material_name,
                 usage_per_unit, unit, scrap_rate, notes, created_at)
                VALUES (?, ?, 'V2.0', '2026-12-11', '2099-12-31', ?, ?, ?, ?, ?, 'V2.0 减糖增果汁升级配方（12/11起新单生效）', ?)
                """,
                (str(b["sku_id"]), str(b["sku_name"]), str(b["material_id"]), str(b["material_name"]),
                 round(float(b["usage_per_unit"] or 0.1) * 1.05, 4), str(b["unit"]), float(b["scrap_rate"] or 0.02), now_iso),
            )
        conn.execute("UPDATE work_orders SET bom_version_locked = 'V1.0' WHERE mo_id = 'MO-2612-001'")
        conn.execute("UPDATE work_orders SET bom_version_locked = 'V2.0' WHERE sku_id = 'SKU-1004' AND due_date >= '2026-12-11' AND is_frozen = 0")

    if conn.execute("SELECT COUNT(*) FROM batch_genealogy").fetchone()[0] == 0:
        fg_rows = conn.execute(
            "SELECT batch_no, sku_id, mo_id FROM finished_goods_batches WHERE remaining_qty > 0 ORDER BY production_date DESC LIMIT 6"
        ).fetchall()
        mat_rows = conn.execute(
            "SELECT material_id, batch_no FROM material_lots ORDER BY expire_date DESC LIMIT 12"
        ).fetchall()
        mat_names = {
            str(r["material_id"]): str(r["material_name"])
            for r in conn.execute("SELECT material_id, material_name FROM materials").fetchall()
        }
        for i, fg in enumerate(fg_rows):
            for j in range(2):
                m = mat_rows[(i * 2 + j) % len(mat_rows)] if mat_rows else None
                if not m:
                    continue
                mid = str(m["material_id"])
                conn.execute(
                    """
                    INSERT INTO batch_genealogy
                    (fg_batch_no, fg_sku_id, mo_id, material_id, material_name, material_lot_no, consumed_qty, unit, recorded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'kg', ?)
                    """,
                    (
                        str(fg["batch_no"]), str(fg["sku_id"]), str(fg["mo_id"] or "MO-2612-001"),
                        mid, mat_names.get(mid, mid), str(m["batch_no"]), round(45.0 + i * 8.5 + j * 12.0, 1), now_iso,
                    ),
                )

    if conn.execute("SELECT COUNT(*) FROM customer_batch_locks").fetchone()[0] == 0:
        fresh = conn.execute(
            "SELECT batch_no, sku_id, remaining_qty FROM finished_goods_batches WHERE remaining_qty >= 80 ORDER BY expiry_date DESC LIMIT 2"
        ).fetchall()
        lock_specs = [
            ("LCK-202612-001", "CUST-SAM", "山姆会员店", "PO-202612-002", "客户要求最新效期≥85%专批锁定，禁止被其他订单挪用"),
            ("LCK-202612-002", "CUST-YH", "永辉超市", "PO-202612-001", "商超大促专供批号锁定，保障门店陈列批次一致"),
        ]
        for idx, b in enumerate(fresh):
            lid, ccode, cname, oid, rsn = lock_specs[idx]
            conn.execute(
                """
                INSERT INTO customer_batch_locks
                (lock_id, customer_code, customer_name, order_id, sku_id, batch_no, locked_qty, reason, status, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, '已锁定', '大客户计划员', ?)
                ON CONFLICT(lock_id) DO NOTHING
                """,
                (lid, ccode, cname, oid, str(b["sku_id"]), str(b["batch_no"]), min(120.0, float(b["remaining_qty"] or 80.0)), rsn, now_iso),
            )


def insert_sales_order_line_record(
    conn: Any,
    *,
    order_id: str,
    customer: str,
    channel: str,
    sku_id: str,
    sku_name: str,
    qty: float,
    unit: str,
    order_date: str,
    due_date: str,
    priority: str,
    notes: str,
    header_id: str,
) -> None:
    """DB 持久化层销售订单行写入。"""
    assert_demo_seed_allowed("wave4a_seed.insert_sales_order_line_record")
    conn.execute(
        """
        INSERT INTO sales_orders
        (order_id, customer, channel, sku_id, sku_name, qty, unit, order_date, due_date,
         priority, order_type, status, notes, header_id, shipped_qty)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'customer_po', '已确认', ?, ?, 0)
        """,
        (order_id, customer, channel, sku_id, sku_name, float(qty), unit, order_date, due_date, priority, notes, header_id),
    )


def update_sales_order_shipment_record(
    conn: Any, *, order_id: str, shipped_qty: float, shipped_at: str, status: str
) -> None:
    """DB 持久化层销售订单行发运实绩更新。"""
    assert_demo_seed_allowed("wave4a_seed.update_sales_order_shipment_record")
    conn.execute(
        "UPDATE sales_orders SET shipped_qty = ?, shipped_at = ?, status = ? WHERE order_id = ?",
        (float(shipped_qty), shipped_at, status, order_id),
    )
