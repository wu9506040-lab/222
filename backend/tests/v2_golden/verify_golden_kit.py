#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P0-3 黄金数据集一键校验器（P1 自动对账基线）。

运行：python backend/tests/v2_golden/verify_golden_kit.py
退出码：0 = 全部通过；1 = 存在失败项。
依赖：Python 3.10+、openpyxl（仅校验工作簿缓存值/公式计数时使用）。
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "backend" / "tests" / "v2_golden"
FIX = GOLDEN / "fixtures"
GS = FIX / "gs"
EXP = GOLDEN / "expected"
WB = ROOT / "data" / "v2_golden" / "SCM_v2_Golden_Dataset.xlsx"
DORIS_DDL = ROOT / "infra" / "doris" / "doris_v2_init_ddl.sql"
PG_DDL = ROOT / "infra" / "postgres" / "pg_v2_control_plane_ddl.sql"

ERRORS: list[str] = []
CHECKS = 0


def check(cond: bool, msg: str) -> None:
    global CHECKS
    CHECKS += 1
    if not cond:
        ERRORS.append(msg)
        print(f"  [FAIL] {msg}")


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_csv(path: Path):
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        return reader.fieldnames or [], list(reader)


def parse_doris_ddl(sql: str) -> dict[str, list[str]]:
    tables: dict[str, list[str]] = {}
    for m in re.finditer(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+(\w+)\s*\((.*?)\n\)", sql, re.S | re.I):
        name, body = m.group(1), m.group(2)
        cols = []
        for line in body.splitlines():
            line = line.strip()
            if not line or line.startswith("--"):
                continue
            cm = re.match(r"^([a-z][a-z0-9_]*)\s+(VARCHAR|DECIMAL|DATE|DATETIME|INT|BIGINT|STRING|BOOLEAN|TINYINT|DOUBLE|FLOAT)\b", line, re.I)
            if cm:
                cols.append(cm.group(1))
        tables[name] = cols
    return tables


def parse_pg_ddl(sql: str) -> dict[str, list[str]]:
    tables: dict[str, list[str]] = {}
    for m in re.finditer(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)\s*\((.*?)\n\);", sql, re.S | re.I):
        name, body = m.group(1), m.group(2)
        cols = []
        for line in body.splitlines():
            line = line.strip()
            if not line or line.startswith("--"):
                continue
            if re.match(r"^(PRIMARY|UNIQUE|CHECK|CONSTRAINT|FOREIGN|KEY|INDEX|EXCLUDE)\b", line, re.I):
                continue
            cm = re.match(r"^([a-z][a-z0-9_]*)\s+", line)
            if cm:
                cols.append(cm.group(1))
        tables[name] = cols
    return tables


DORIS_COLS = parse_doris_ddl(DORIS_DDL.read_text(encoding="utf-8"))
PG_COLS = parse_pg_ddl(PG_DDL.read_text(encoding="utf-8"))

CSV_TABLE_MAP = {
    "dwd_scm_item_master.csv": "dwd_scm_item_master",
    "dwd_scm_bom_routing.csv": "dwd_scm_bom_routing",
    "dwd_scm_sales_order.csv": "dwd_scm_sales_order",
    "dwd_scm_shipment_daily.csv": "dwd_scm_shipment_daily",
    "dwd_scm_inventory_batch.csv": "dwd_scm_inventory_batch",
    "dwd_scm_supply_in_transit.csv": "dwd_scm_supply_in_transit",
    "dwd_scm_exception_event.csv": "dwd_scm_exception_event",
    "dws_scm_inventory_available.csv": "dws_scm_inventory_available",
    "dws_scm_line_capacity_daily.csv": "dws_scm_line_capacity_daily",
}
PG_TABLE_MAP = {
    "pg_cfg_control_plane_versions.json": "cfg_control_plane_versions",
    "pg_cfg_business_dictionary.json": "cfg_business_dictionary",
    "pg_ai_experience_rules.json": "ai_experience_rules",
}


def num(x) -> float:
    return float(str(x).strip())


def main() -> int:
    # ------------------------------------------------------------------ 1. manifest 与基线文件
    print("[1/6] 基线文件 / DDL 表头 / manifest 哈希")
    manifest = load_json(FIX / "manifest.json")
    check(manifest.get("spec_version") == "P0-3-SPEC-001@v1.0.2", "manifest spec_version 应为 v1.0.2")
    check(len(manifest["files"]) == 12, "manifest 应覆盖 12 个基线数据文件")
    mfiles = {e["file"]: e for e in manifest["files"]}
    check(set(mfiles) == set(CSV_TABLE_MAP) | set(PG_TABLE_MAP), "manifest 文件清单与期望不一致")

    csv_rows: dict[str, list[dict[str, str]]] = {}
    for fname, table in CSV_TABLE_MAP.items():
        p = FIX / fname
        check(p.exists(), f"缺少基线文件 {fname}")
        if not p.exists():
            continue
        header, rows = load_csv(p)
        csv_rows[table] = rows
        ddls = DORIS_COLS.get(table)
        check(bool(ddls), f"DDL 未解析到 Doris 表 {table}")
        check(header == ddls, f"{fname} 表头与 DDL 不一致")
        e = mfiles.get(fname, {})
        b = p.read_bytes()
        check(e.get("rows") == len(rows), f"{fname} 行数与 manifest 不一致")
        check(e.get("bytes") == len(b), f"{fname} 字节数与 manifest 不一致")
        check(e.get("sha256") == hashlib.sha256(b).hexdigest(), f"{fname} sha256 与 manifest 不一致")
        check(b"\r\n" not in b, f"{fname} 存在 CRLF（应统一 LF）")
        check(all(r.get("tenant_id") == "T_GD01" for r in rows), f"{fname} 存在非 T_GD01 租户")
        check(len(rows) == len({tuple(r.items()) for r in rows}) or len(rows) == len({json.dumps(r, sort_keys=True) for r in rows}), f"{fname} 存在完全重复行")

    for fname, table in PG_TABLE_MAP.items():
        p = FIX / fname
        check(p.exists(), f"缺少 PG 夹具 {fname}")
        if not p.exists():
            continue
        rows = load_json(p)
        check(isinstance(rows, list) and len(rows) > 0, f"{fname} 应为非空数组")
        ddls = PG_COLS.get(table)
        check(bool(ddls), f"DDL 未解析到 PG 表 {table}")
        for i, row in enumerate(rows):
            check(list(row.keys()) == ddls, f"{fname}[{i}] 字段/顺序与 PG DDL 不一致: {list(row.keys())}")
        e = mfiles.get(fname, {})
        b = p.read_bytes()
        check(e.get("rows") == len(rows), f"{fname} 行数与 manifest 不一致")
        check(e.get("bytes") == len(b), f"{fname} 字节数与 manifest 不一致")
        check(e.get("sha256") == hashlib.sha256(b).hexdigest(), f"{fname} sha256 与 manifest 不一致")
        check(b"\r\n" not in b, f"{fname} 存在 CRLF（应统一 LF）")
        check(len(rows) == len({json.dumps(r, sort_keys=True) for r in rows}), f"{fname} 存在重复行")

    # ------------------------------------------------------------------ 2. 引用完整性与 DWS 口径
    print("[2/6] 引用完整性 / DWS 聚合 / 产能公式")
    items = {r["item_code"]: r for r in csv_rows["dwd_scm_item_master"]}
    check(len(items) == 10, "物料主档应为 10 行")
    for table, key in [("dwd_scm_bom_routing", "parent_item_code"), ("dwd_scm_bom_routing", "child_item_code"),
                       ("dwd_scm_sales_order", "item_code"), ("dwd_scm_inventory_batch", "item_code"),
                       ("dwd_scm_supply_in_transit", "item_code")]:
        for r in csv_rows[table]:
            check(r[key] in items, f"{table}.{key}={r.get(key)} 不在物料主档")

    # DWS 库存 = DWD 批次聚合（仅基线：exception_event 0 行）
    agg = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])  # total, usable, qc_blocked, near_expiry
    shelf = {k: (int(float(v["shelf_life_days"])) if v["shelf_life_days"] else None) for k, v in items.items()}
    snap_d = date.fromisoformat("2027-01-03")
    for r in csv_rows["dwd_scm_inventory_batch"]:
        key = (r["item_code"], r["snapshot_date"], r["warehouse_code"])
        qty = num(r["on_hand_qty"])
        agg[key][0] += qty
        if r["qc_status"] != "AVAILABLE":
            agg[key][2] += qty
            continue
        sl = shelf.get(r["item_code"])
        near = False
        if sl is not None and r["expiry_date"]:
            remain = (date.fromisoformat(r["expiry_date"]) - snap_d).days
            near = remain * 3 < sl
        if near:
            agg[key][3] += qty
        else:
            agg[key][1] += qty
    for r in csv_rows["dws_scm_inventory_available"]:
        key = (r["item_code"], r["snapshot_date"], r["warehouse_code"])
        check(num(r["total_on_hand_qty"]) == num(r["usable_available_qty"]) + num(r["qc_blocked_qty"]) + num(r["near_expiry_qty"]), f"DWS 库存拆分不平 {key}")
        for idx, (col, label) in enumerate([("total_on_hand_qty", "total"), ("usable_available_qty", "usable"), ("qc_blocked_qty", "qc_blocked"), ("near_expiry_qty", "near_expiry")]):
            check(abs(num(r[col]) - agg[key][idx]) < 1e-6, f"DWS {label} 与 DWD 不一致 {key}: {r[col]} vs {agg[key][idx]}")
    # 在途 7 天口径
    transit = defaultdict(float)
    snap = snap_d
    for r in csv_rows["dwd_scm_supply_in_transit"]:
        eta = date.fromisoformat(r["eta_date"])
        if snap < eta <= snap + timedelta(days=7):
            transit[r["item_code"]] += num(r["in_transit_qty"])
    for r in csv_rows["dws_scm_inventory_available"]:
        if r["item_type"] == "RM":
            check(abs(num(r["in_transit_7d_qty"]) - transit[r["item_code"]]) < 1e-6, f"在途 7 天口径不一致 {r['item_code']}")

    oee = {"LN-01": 0.85, "LN-02": 0.80, "LN-03": 0.75}
    for r in csv_rows["dws_scm_line_capacity_daily"]:
        eff = round(num(r["planned_shift_hours"]) * oee[r["line_code"]], 2)
        expect_net = round(eff - num(r["downtime_deduct_hours"]), 2)
        check(abs(num(r["net_available_hours"]) - expect_net) < 1e-6, f"产能公式不成立 {r['line_code']} {r['calendar_date']}")

    # ------------------------------------------------------------------ 3. 经验规则 & 控制面/字典
    print("[3/6] PG 控制面 / 经验规则 / 业务字典")
    rules = load_json(FIX / "pg_ai_experience_rules.json")
    rmap = {r["rule_code"]: r for r in rules}
    check(len(rules) == 2 and set(rmap) == {"EXP-GS06-R01", "EXP-DEFAULT-SOFT-01"}, "经验规则应为 EXP-GS06-R01 + EXP-DEFAULT-SOFT-01 两条")
    hard = rmap.get("EXP-GS06-R01", {})
    soft = rmap.get("EXP-DEFAULT-SOFT-01", {})
    check(hard.get("constraint_strength") == "HARD" and hard.get("priority_weight") == 90, "EXP-GS06-R01 应为 HARD / weight 90")
    check(hard.get("status") == "DRAFT", "EXP-GS06-R01 基线夹具状态应为 DRAFT")
    check("人工显式升格 HARD 特例" in hard.get("title_zh", ""), "EXP-GS06-R01 标题应标注人工显式升格 HARD 特例")
    note = (hard.get("conflict_detail_json") or {}).get("note", "")
    check("人工显式升格 HARD 特例" in note and hard.get("conflict_detail_json", {}).get("manual_escalation") is True, "EXP-GS06-R01 conflict_detail_json 应标注 manual_escalation")
    check(hard.get("scope_json") == {"factory_code": "FAC01", "customer_codes": ["CUST-A-02"]}, "EXP-GS06-R01 scope_json 不符")
    check(hard.get("compiled_dsl_json") == {"type": "NO_DEFER_BY_CUSTOMER", "customer_code": "CUST-A-02", "max_delay_days": 0}, "EXP-GS06-R01 compiled_dsl_json 不符")
    check(hard.get("conflict_check_status") == "PASSED" and hard.get("hit_count") == 0, "EXP-GS06-R01 冲突预检/命中次数不符")
    check(soft.get("constraint_strength") == "SOFT", "默认规则 EXP-DEFAULT-SOFT-01 必须为 SOFT")
    check(1 <= int(soft.get("priority_weight", 0)) <= 100 and soft.get("priority_weight") == 40, "默认 SOFT 规则应带合法 priority_weight=40")
    check(soft.get("conflict_check_status") == "PASSED", "默认 SOFT 规则应带冲突预检 PASSED")
    check(soft.get("status") == "ACTIVE" and (soft.get("conflict_detail_json") or {}).get("result") == "NO_CONFLICT", "默认 SOFT 规则状态/预检详情不符")

    cp = load_json(FIX / "pg_cfg_control_plane_versions.json")
    check({r["config_domain"] for r in cp} == {"LINES", "SHIFTS_CALENDAR", "CONSTRAINTS_5M1E", "PLANNING_MODE"}, "控制面应含 4 个域")
    pm = next(r for r in cp if r["config_domain"] == "PLANNING_MODE")
    check(pm["payload_json"].get("default_plan_mode") == "MTS" and pm["payload_json"].get("sku_overrides") == {"FG-MTO-01": "MTO", "FG-MTO-02": "MTO"}, "基线 PLANNING_MODE 不符")
    bd = load_json(FIX / "pg_cfg_business_dictionary.json")
    check(len(bd) == 6, "业务字典应为 6 条")
    otif = [r for r in bd if r["term_code"] == "otif_rate"]
    v1 = next(r for r in otif if r["version_no"] == 1)
    v2 = next(r for r in otif if r["version_no"] == 2)
    check(v1["status"] == "ACTIVE" and v1["formula_expression"] == "SUM(on_time_qty) / SUM(shipped_qty)", "otif_rate v1 公式/状态不符")
    check(v2["status"] == "DRAFT" and v2["formula_expression"] == "AVG_over_item(SUM(on_time_qty) / SUM(shipped_qty))", "otif_rate v2 公式/状态不符")
    profit = next(r for r in bd if r["term_code"] == "profit_amount_nullable")
    check(profit["formula_expression"] is None, "profit_amount_nullable 一期应恒为空公式")

    # ------------------------------------------------------------------ 4. GS 覆盖层
    print("[4/6] GS-03/04/05 事件覆盖层")
    gs_files = sorted(p.name for p in GS.iterdir() if p.is_file())
    expected_gs = {"GS-03_exception_event.csv", "GS-03_overlay.json", "GS-04_exception_event.csv", "GS-04_overlay.json", "GS-05_exception_event.csv", "GS-05_overlay.json"}
    check(set(gs_files) == expected_gs, f"fixtures/gs 文件集合应恰为 6 个，实际 {gs_files}")
    ev_ddl = DORIS_COLS.get("dwd_scm_exception_event", [])
    ev_expect = {
        "GS-03": ("EV-GS03-001", "RUSH_ORDER"),
        "GS-04": ("EV-GS04-001", "LINE_OUTAGE"),
        "GS-05": ("EV-GS05-001", "RM_QC_REJECT"),
    }
    for sc, (eid, etype) in ev_expect.items():
        ov = load_json(GS / f"{sc}_overlay.json")
        header, rows = load_csv(GS / f"{sc}_exception_event.csv")
        check(header == ev_ddl, f"{sc} 事件 CSV 表头与 DDL 不一致")
        check(len(rows) == 1, f"{sc} 事件 CSV 应恰有 1 行")
        if rows:
            check(rows[0]["event_id"] == eid and rows[0]["event_type"] == etype, f"{sc} 事件 ID/类型不符")
            check(rows[0]["factory_code"] == "FAC01" and rows[0]["tenant_id"] == "T_GD01", f"{sc} 事件租户/工厂不符")
            for k, v in rows[0].items():
                jv = ov["exception_event"].get(k)
                jv_s = "" if jv is None else (f"{jv:.4f}" if k == "affected_qty" else str(jv))
                check(v == jv_s, f"{sc} CSV 与 overlay JSON 字段 {k} 不一致: {v!r} vs {jv_s!r}")
            check(rows[0]["raw_description"] == ov["exception_event"]["raw_description"], f"{sc} 口语原文不一致")
    ov3 = load_json(GS / "GS-03_overlay.json")
    check(len(ov3["orders_append"]) == 1 and ov3["orders_append"][0]["order_no"] == "SO-2611", "GS-03 应含追加订单 SO-2611")
    check(ov3["orders_append"][0]["customer_code"] == "CUST-KA-01" and ov3["orders_append"][0]["due_date"] == "2027-01-06", "GS-03 追加订单客户/交期不符")
    ov4 = load_json(GS / "GS-04_overlay.json")
    cap = {(r["calendar_date"], r["line_code"]): r for r in ov4["capacity_overrides"]}
    check(set(cap) == {("2027-01-07", "LN-02"), ("2027-01-08", "LN-02")}, "GS-04 产能覆盖日期/产线不符")
    for k, r in cap.items():
        check(num(r["net_available_hours"]) == 0.0 and num(r["overtime_cap_hours"]) == 0.0, f"GS-04 覆盖 {k} 净产能/加班上限应为 0")
        check(num(r["downtime_deduct_hours"]) == num(r["effective_hours"]) == 6.4, f"GS-04 覆盖 {k} downtime_deduct 应等于 effective=6.4")
    ov5 = load_json(GS / "GS-05_overlay.json")
    check(ov5["inventory_overrides"]["batch"]["batch_no"] == "B-RM01-2606" and ov5["inventory_overrides"]["batch"]["to_qc_status"] == "REJECTED", "GS-05 拒收批次覆盖不符")
    check(ov5["inventory_overrides"]["rm_01_after"] == {"usable_available_qty": 2000.0, "qc_blocked_qty": 600.0, "total_on_hand_qty": 2600.0}, "GS-05 RM-01 场景库存不符")
    check(len(ov5["pre_replan_blocked_work_orders"]) == 2 and abs(ov5["pre_replan_total_shortage_kg"] - 171.52) < 1e-9, "GS-05 阻塞工单/缺口不符")

    # ------------------------------------------------------------------ 5. expected 断言
    print("[5/6] expected/GS-01..07 断言与 fixture 交叉核对")
    exp_files = sorted(p.name for p in EXP.glob("GS-*.json"))
    check(exp_files == [f"GS-0{i}.json" for i in range(1, 8)], f"expected 应含 GS-01..07，实际 {exp_files}")
    exps = {}
    for i in range(1, 8):
        p = EXP / f"GS-0{i}.json"
        check(p.exists(), f"缺少 {p.name}")
        if not p.exists():
            continue
        d = load_json(p)
        exps[f"GS-0{i}"] = d
        check(d.get("schema_version") == "p0-3-expected/1.0" and d.get("scenario_id") == f"GS-0{i}", f"{p.name} schema/scenario_id 不符")
        check(len(d.get("assertions", [])) >= 3, f"{p.name} 断言应 ≥3 条")
        ids = [a["id"] for a in d.get("assertions", [])]
        check(len(ids) == len(set(ids)) and all(x.startswith(f"GS0{i}-") for x in ids), f"{p.name} 断言 ID 不唯一/前缀不符")
        check(all({"id", "metric", "op", "expected"} <= set(a) for a in d["assertions"]), f"{p.name} 存在缺字段断言")
    if "GS-02" in exps:
        patch = exps["GS-02"]["overlay"]["patch"]
        check(patch["payload_json"]["sku_overrides"]["FG-MTS-02"] == "MTO" and patch["version_no"] == 2 and patch["effective_from"] == "2027-01-04", "GS-02 PLANNING_MODE v2 补丁不符")
    for sc in ("GS-03", "GS-04", "GS-05"):
        if sc in exps:
            ovp = ROOT / exps[sc]["overlay"]
            check(ovp.exists(), f"{sc} overlay 路径不存在: {ovp}")
            check(set(exps[sc].get("plans", {})) == {"A", "B", "C"}, f"{sc} 应定义 A/B/C 三方案")
    # GS-07 从历史发运独立重算
    ship = csv_rows["dwd_scm_shipment_daily"]
    total_on = sum(num(r["on_time_qty"]) for r in ship)
    total_sh = sum(num(r["shipped_qty"]) for r in ship)
    v1_val = round(total_on / total_sh, 4)
    by_item = defaultdict(lambda: [0.0, 0.0])
    for r in ship:
        by_item[r["item_code"]][0] += num(r["on_time_qty"])
        by_item[r["item_code"]][1] += num(r["shipped_qty"])
    per = {k: round(v[0] / v[1], 4) for k, v in sorted(by_item.items())}
    v2_val = round(sum(per.values()) / len(per), 4)
    check(v1_val == 0.9 and v2_val == 0.875 and round(v2_val - v1_val, 4) == -0.025, f"GS-07 独立重算不符: {v1_val}/{v2_val}")
    check(per == {"FG-MTS-01": 0.9, "FG-MTS-02": 0.8, "FG-MTS-03": 1.0, "FG-MTS-04": 0.8}, f"GS-07 逐物料值不符: {per}")
    if "GS-07" in exps:
        d = exps["GS-07"]["dictionary"]["otif_rate"]
        check(abs(d["v1"]["value"] - v1_val) < 1e-9 and abs(d["v2"]["value"] - v2_val) < 1e-9 and abs(d["v2"]["delta"] + 0.025) < 1e-9, "GS-07 expected 数值与重算不一致")
        check(d["v2"]["by_item"] == per, "GS-07 expected 逐物料值与重算不一致")

    # ------------------------------------------------------------------ 6. Excel 真值表缓存值核对
    print("[6/6] Excel 真值表（data/v2_golden）缓存值/公式/方案 KPI 对账")
    check(WB.exists(), f"缺少工作簿 {WB}")
    if WB.exists():
        try:
            import openpyxl
        except ImportError:
            check(False, "缺少 openpyxl，请先 pip install openpyxl==3.1.5")
            openpyxl = None
        if openpyxl:
            wbv = openpyxl.load_workbook(WB, data_only=True)
            wbf = openpyxl.load_workbook(WB, data_only=False)
            check(len(wbv.sheetnames) == 15, f"工作簿应有 15 个 Sheet，实际 {len(wbv.sheetnames)}")
            err_vals = []
            formulas = 0
            for sn in wbf.sheetnames:
                wsf, wsv = wbf[sn], wbv[sn]
                for row in wsf.iter_rows():
                    for c in row:
                        if isinstance(c.value, str) and c.value.startswith("="):
                            formulas += 1
                            v = wsv[c.coordinate].value
                            if isinstance(v, str) and v.startswith("#"):
                                err_vals.append(f"{sn}!{c.coordinate}={v}")
            check(not err_vals, f"工作簿存在公式错误值: {err_vals[:5]}")
            check(formulas == 2370, f"工作簿公式数应按 S3 锁定为 2370，实际 {formulas}")
            s90 = wbv["S90_Checks"]
            check(s90["B30"].value == "PASS", f"S90_Checks!B30 应为 PASS，实际 {s90['B30'].value!r}")
            check(all(s90.cell(r, 4).value == "OK" for r in range(18, 30)), "S90_Checks!D18:D29 应全为 OK")
            check(all(s90.cell(r, 2).value == "OK" for r in range(5, 15)), "S90_Checks!B5:B14 十方案应为 OK")
            check(s90["B29"].value == 10 and s90["B18"].value == 0 and s90["B19"].value == 0 and s90["B20"].value == 0 and s90["B22"].value == 0 and s90["B23"].value == 0, "S90 基线钩子值不符")
            check([s90[f"{col}26"].value for col in ("B", "C", "D")] == ["OK", "OK", "OK"], "S90 GS-03 断言汇总不符")
            check(s90["B27"].value == "OK" and s90["B28"].value == "OK", "S90 GS-04/05 断言汇总不符")

            s09 = wbv["S09_KPI"]
            check(abs(s09["B17"].value - 1.0) < 1e-9 and abs(s09["E11"].value - 2.3) < 1e-9, "S09 OTIF/DOS 不符")
            check(s09["B18"].value == 12 and s09["B19"].value == 530 and abs(s09["B20"].value) < 1e-9, "S09 换型/加班不符")
            check(abs(s09["B11"].value - 2740) < 1e-9 and abs(s09["C11"].value - 450) < 1e-9 and s09["B15"].value == 1475 and s09["B16"].value == 1475, "S09 总量/期末/到期交付不符")
            check("NULL" in str(s09["B23"].value), "S09 profit_amount_nullable 应显式 NULL")

            # S90 row -> expected plan
            row_map = {
                "GS-01": 5,
                "GS-03:A": 6, "GS-03:B": 7, "GS-03:C": 8,
                "GS-04:A": 9, "GS-04:B": 10, "GS-04:C": 11,
                "GS-05:A": 12, "GS-05:B": 13, "GS-05:C": 14,
            }
            col_map = {"otif_rate": 3, "inventory_dos_total": 4, "changeover_count": 5, "changeover_minutes": 6, "overtime_hours": 7, "shortage_qty": 8, "changed_work_orders": 9}
            for key, r in row_map.items():
                if key == "GS-01":
                    pl = {k: s09[v].value for k, v in {"otif_rate": "B17", "inventory_dos_total": "E11", "changeover_count": "B18", "changeover_minutes": "B19"}.items()}
                else:
                    sc, pn = key.split(":")
                    pl = exps.get(sc, {}).get("plans", {}).get(pn)
                if not pl:
                    continue
                for k, ci in col_map.items():
                    if k not in pl:
                        continue
                    got = s90.cell(r, ci).value
                    check(got is not None and abs(float(got) - float(pl[k])) < 1e-6, f"S90 {key}.{k} 与 expected 不一致: {got} vs {pl[k]}")
                check(s90.cell(r, 2).value == "OK", f"S90 {key} hard_constraints 不是 OK")
            # GS-03/04/05 专项断言区
            check(wbv["S20_GS03"]["C28"].value == "OK" and wbv["S21_GS04"]["C28"].value == "OK" and wbv["S22_GS05"]["C27"].value == "OK", "场景 Sheet 断言汇总应全为 OK")
            check(wbv["S20_GS03"]["C18"].value == 120 and wbv["S21_GS04"]["D19"].value == 1 and wbv["S22_GS05"]["B18"].value == 2, "场景 Sheet 关键覆盖值不符")

    # ------------------------------------------------------------------ summary
    print("-" * 60)
    if ERRORS:
        print(f"VERIFY_GOLDEN_KIT: FAIL (checks={CHECKS}, errors={len(ERRORS)})")
        for e in ERRORS:
            print("  -", e)
        return 1
    print(f"VERIFY_GOLDEN_KIT: PASS (checks={CHECKS}, errors=0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
