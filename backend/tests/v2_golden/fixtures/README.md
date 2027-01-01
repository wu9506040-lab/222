# P0-3 基线夹具说明（`backend/tests/v2_golden/fixtures/`）

- 规格版本：`P0-3-SPEC-001@v1.0.2`（见 `docs/v2_p0/P0_3_Golden_Dataset_Spec.md`）
- 负责角色：Worker-A（数据与契约）；**S3 复核修订**：S3 可行排程发现原料需求因预排/插单提前，按 S1 §7.2 约束前移在途 ETA 并补充少量原料余量（详见 §3、§4 变更记录），数量/日期口径仍符合规格；**P0-3-Final**：补 1 条默认 `SOFT` 经验规则 + 保留 `EXP-GS06-R01` 人工显式升格 HARD 特例，manifest 同步刷新
- 生成方式：按 DDL 列顺序生成，UTF-8（无 BOM）、`\n` 换行；重复生成前比对 `manifest.json` 的 sha256
- 基线 `dwd_scm_exception_event.csv` 仅表头（0 行）；GS-03/04/05 事件覆盖层在 `fixtures/gs/` 中，不混入基线

## 1. 文件与行数

| 文件 | 行数 | 说明 |
| :--- | ---: | :--- |
| `dwd_scm_item_master.csv` | 10 | 6 成品 + 4 原料 |
| `dwd_scm_bom_routing.csv` | 33 | 9 条「父项×产线」路线 × BOM 子项 |
| `dwd_scm_sales_order.csv` | 10 | 9 张 OPEN + 1 张 PARTIAL（SO-2609） |
| `dwd_scm_shipment_daily.csv` | 120 | 4 个 MTS 成品 × 30 天（2026-12-05 ~ 2027-01-03） |
| `dwd_scm_inventory_batch.csv` | 16 | 9 个成品批次 + 7 个原料批次 |
| `dwd_scm_supply_in_transit.csv` | 7 | 4 个 RM-01 在途 + RM-02/03/04 各 1 条 |
| `dwd_scm_exception_event.csv` | 0 | 仅表头 |
| `dws_scm_inventory_available.csv` | 9 | 5 个有库存成品 + 4 个原料 |
| `dws_scm_line_capacity_daily.csv` | 42 | 14 天 × 3 产线 |
| `pg_cfg_control_plane_versions.json` | 4 | LINES / SHIFTS_CALENDAR / CONSTRAINTS_5M1E / PLANNING_MODE 各 v1 |
| `pg_cfg_business_dictionary.json` | 6 | 含 `otif_rate` v1 ACTIVE 与 v2 DRAFT |
| `pg_ai_experience_rules.json` | 2 | `EXP-GS06-R01` 人工显式升格 HARD 特例（DRAFT）+ `EXP-DEFAULT-SOFT-01` 默认 SOFT 软约束（ACTIVE，priority 40，冲突预检 PASSED） |
| `manifest.json` | — | 上述 12 个数据文件的行数、字节数、sha256 |

## 2. 原料批次逐行明细（`dwd_scm_inventory_batch.csv`）

所有原料行：`tenant_id=T_GD01`、`snapshot_date=2027-01-03`、`warehouse_code=WH-RM`、`item_type=RM`、`allocated_qty=0.0000`、`updated_at=2027-01-03 20:00:00`。

| batch_no | item_code | on_hand_qty | qc_status | mfg_date | expiry_date | 备注 |
| :--- | :--- | ---: | :--- | :--- | :--- | :--- |
| `B-RM01-2601` | RM-01 | 1100 | AVAILABLE | 2026-12-31 | 2027-01-05 | 有效，覆盖 01-04/01-05 需求 |
| `B-RM01-2606` | RM-01 | 600 | AVAILABLE | 2027-01-01 | 2027-01-06 | GS-05 指定批次，场景中转 REJECTED |
| `B-RM01-2605` | RM-01 | 300 | AVAILABLE | 2027-01-02 | 2027-01-07 | 有效 |
| `B-RM01-2602` | RM-01 | 600 | AVAILABLE | 2027-01-03 | 2027-01-08 | 有效 |
| `B-RM02-2601` | RM-02 | 300 | AVAILABLE | 2027-01-01 | 2027-06-30 | 效期覆盖计划期 |
| `B-RM03-2601` | RM-03 | 800 | AVAILABLE | 2026-12-31 | 2027-03-31 | 效期覆盖计划期 |
| `B-RM04-2601` | RM-04 | 1500 | AVAILABLE | 2026-12-20 | （空） | 非效期品（`shelf_life_days=NULL`） |

所有原料在库批次均满足 `mfg_date + shelf_life_days = expiry_date`（RM-04 无有效期），且全部为 `AVAILABLE`、非临期（`remaining_days × 3 ≥ shelf_life_days`），全部计入 `usable_available_qty`。

## 3. 在途逐行明细（`dwd_scm_supply_in_transit.csv`，S3 修订后）

公共字段：`supply_line_no=1`、`supply_type=PO`、`target_warehouse_code=WH-RM`、`supplier_code=SUP-01`、`supply_status=IN_TRANSIT`、`updated_at=2027-01-03 20:00:00`。

| supply_doc_no | item_code | in_transit_qty | eta_date | 说明 |
| :--- | :--- | ---: | :--- | :--- |
| `PO-2601` | RM-01 | 3000 | 2027-01-05 | **基线齐套必需的紧约束在途**：去掉该行，S2 逐日净需求基线出现原料短缺 |
| `PO-2602` | RM-01 | 2800 | 2027-01-07 | 接续 RM-01 需求 |
| `PO-2603` | RM-01 | 3000 | 2027-01-09 | 接续 RM-01 需求 |
| `PO-2604` | RM-01 | 1550 | 2027-01-12 | 接续 RM-01 需求并留出 GS-03 插单余量 |
| `PO-2605` | RM-02 | 250 | 2027-01-08 | 接续 RM-02 需求 |
| `PO-2606` | RM-03 | 900 | 2027-01-07 | 接续 RM-03 需求并留出 GS-03 插单余量 |
| `PO-2607` | RM-04 | 1200 | 2027-01-08 | 接续 RM-04 需求并留出 GS-03 插单余量 |

`dws_scm_inventory_available.in_transit_7d_qty` 只统计 `2027-01-04 ~ 2027-01-10` 到货的在途（`snapshot_date < eta_date <= snapshot_date+7`）：

| item_code | in_transit_7d_qty | 构成 |
| :--- | ---: | :--- |
| `RM-01` | 8800 | PO-2601(3000) + PO-2602(2800) + PO-2603(3000) |
| `RM-02` | 250 | PO-2605(250) |
| `RM-03` | 900 | PO-2606(900) |
| `RM-04` | 1200 | PO-2607(1200) |

## 4. 齐套验证结论（S2 钩子复验，S3 修订后）

以 S1 §8.2 逐日净需求（同日产出）为需求日期，按 FEFO + A-10（在途 ETA 当日可用）重放：

| 场景 | 结果 |
| :--- | :--- |
| 基线（在库 + 全部在途） | 4 个原料 14 天全部 100% 齐套，无阻塞 |
| 基线扣除 `B-RM01-2606` 的 600 kg（GS-05 覆盖） | RM-01 在 2027-01-17 出现短缺 229.08 kg → 阻塞工单清单非空 |
| 去掉 `PO-2601` 单条在途 | 2027-01-08 短缺 198.44 kg；01-14 短缺 664.24 kg；01-15 短缺 823.14 kg；01-16 短缺 480.42 kg；01-17 短缺 480.42 kg → 基线齐套必需 |
| 去掉全部在途 | 2027-01-07 起连续短缺（01-07 缺 1636.74 kg、01-08 缺 1361.70 kg…） |

> S3 实际可行排程（预排/集中批次）带来的原料需求前移已在 `data/v2_golden/SCM_v2_Golden_Dataset.xlsx`（S08/S90）重新校验：10 个方案（基线 + GS-03/04/05 各 3 方案）**全部原料齐套**、拒收批次分配量 0。

## 5. 夹具假设（与规格 v1.0.1 的 A-10 / A-11 一致）

1. 在途到货按 `eta_date` 当日可用；不建模在途到货的批次号与效期（`dwd_scm_supply_in_transit` DDL 无批次/效期列），效期与临期判定只作用于 `dwd_scm_inventory_batch` 在库批次。
2. 原料在库批次 `allocated_qty=0`，按 FEFO（`expiry_date` 升序）齐套。
3. 所有数值均为合成夹具数据；业务服务与求解器代码不得写死本文件中的字面量。

## 6. 变更记录（S3 复核修订）

| 版本 | 变化 | 原因 |
| :--- | :--- | :--- |
| S2 初版 → S3 复核修订 | PO-2601 ETA 2027-01-06→01-05；PO-2602 ETA 01-09→01-07；PO-2603 ETA 01-13→01-09；PO-2604 ETA 01-15→01-12 且数量 1200→1550；PO-2605 ETA 01-11→01-08；PO-2606 ETA 01-11→01-07 且数量 800→900；PO-2607 ETA 01-11→01-08 且数量 1100→1200 | S3 可行排程（受停机、周日不排产、插单约束）把部分原料需求提前；按 S1 §7.2「在途须早于对应需求日」与「基线齐套必须依赖至少 1 条在途」调整 ETA 并预留 GS-03 插单余量；S2 校验器与 manifest 已重新生成并通过（exit 0） |
| P0-3-Final | `pg_ai_experience_rules.json` 行数 1→2；`EXP-GS06-R01` 保留并明确标注人工显式升格 HARD 特例；新增 `EXP-DEFAULT-SOFT-01`；manifest 同步；新增 `fixtures/gs/`、`expected/GS-01..07.json`、`verify_golden_kit.py`；工作簿迁移 `data/v2_golden/` 并修复 VRT 列宽截断 | 对齐 RFC ADR-04 默认 SOFT 软约束并固化 P1 自动对账断言/VRT；见 §7、§8 |

## 7. 经验规则（ADR-04：默认 SOFT，HARD 仅人工显式升格特例）

| rule_code | 强度 | 关键字段 | 用途 |
| :--- | :--- | :--- | :--- |
| `EXP-GS06-R01` | `HARD`（**人工显式升格 HARD 特例**） | `priority_weight=90`、`status=DRAFT`、`conflict_check_status=PASSED`、`scope_json={factory_code:FAC01,customer_codes:[CUST-A-02]}`、`compiled_dsl_json={type:NO_DEFER_BY_CUSTOMER,customer_code:CUST-A-02,max_delay_days:0}`、`source_exception_id=EV-GS04-001` | 仅供 GS-06 演示“人工否决方案 B 后显式升格”；`title_zh` 与 `conflict_detail_json` 均带“人工显式升格 HARD 特例”标注，**不是默认规则强度** |
| `EXP-DEFAULT-SOFT-01` | `SOFT`（默认软约束） | `priority_weight=40`、`status=ACTIVE`、`conflict_check_status=PASSED`、`conflict_detail_json={checked_against:[EXP-GS06-R01],result:NO_CONFLICT}`、`scope_json={factory_code:FAC01}`、`compiled_dsl_json={type:PREFER_CONSECUTIVE_SAME_CATEGORY,group_by:category_code,soft_penalty_weight:40,allow_violation:true}` | P1 求解器默认经验规则样本：软约束参与目标权重、可被交期/硬约束覆盖；禁止把默认经验规则误写成 HARD |

## 8. GS 场景覆盖层与 expected 断言（P0-3-Final）

- `backend/tests/v2_golden/fixtures/gs/`（仅 GS-03/04/05 覆盖层，6 个文件）：
  - `GS-03_exception_event.csv` + `GS-03_overlay.json`（`EV-GS03-001` RUSH_ORDER 120 箱 + 追加订单 `SO-2611`）
  - `GS-04_exception_event.csv` + `GS-04_overlay.json`（`EV-GS04-001` LINE_OUTAGE + LN-02 01-07/01-08 产能/加班上限覆盖为 0）
  - `GS-05_exception_event.csv` + `GS-05_overlay.json`（`EV-GS05-001` RM_QC_REJECT + `B-RM01-2606` 600kg 转 REJECTED、RM-01 可用 2000/冻结 600/总库存 2600、重排前 2 张阻塞工单 171.52kg）
- `backend/tests/v2_golden/expected/GS-01.json` … `GS-07.json`：7 大黄金场景精简机器断言（含 GS-01/02/03/04/05 精确 KPI、GS-06 闭环、GS-07 字典试算）。
- 一键校验：`python backend/tests/v2_golden/verify_golden_kit.py`（校验 DDL 表头、PK/FK/DWS/产能、manifest 哈希、规则/AI 经验、GS 覆盖层、expected 交叉核对、Excel 缓存值/公式/方案 KPI；必须退出码 0）。
