# SCM v2 P0-3 自审与对抗评审报告 — S1 规格冻结

| 项目 | 内容 |
| :--- | :--- |
| 阶段 | P0-3 / S1：黄金数据集规格冻结 |
| 日期 | 2027-01-01 |
| 状态 | 已完成自审与对抗评审，**等待用户审核确认后进入 S2** |
| 交付版本 | `docs/v2_p0/P0_3_Golden_Dataset_Spec.md` v1.0 |
| 角色模式 | 单会话串行分片（Lead → Reviewer 独立重读视角），未虚构并发日志 |

## 1. 专员分工与改动文件清单

| 角色 | 本轮动作 | 写入文件 | 越权检查 |
| :--- | :--- | :--- | :--- |
| Lead | 撰写并修订 S1 规格书、汇总本报告 | `docs/v2_p0/P0_3_Golden_Dataset_Spec.md`、`docs/v2_p0/reviews/P0_3_Gate_Report.md` | 无越权：未改 DDL、未写夹具/代码 |
| Worker-A（数据与契约） | 本轮未参与（S2 启动） | 无 | 符合 |
| Worker-B（求解与公式） | 本轮未参与（S3 启动） | 无 | 符合 |
| Worker-C（前端） | P0-3 全程不参与 | 无 | 符合 |
| Reviewer（独立对抗评审） | 从磁盘重读规格，逐条核对 DDL、独立复算数值、检查逻辑一致性 | `docs/v2_p0/reviews/P0_3_Reviewer_Report.md` | 无越权：未改规格/代码/数据 |

`git status --short` 原始输出（证明未修改任何已跟踪基线文件）：

```
?? cd
?? docker-compose.doris.yml
?? docs/v2_p0/P0_3_Golden_Dataset_Spec.md
?? doris_v2_init_ddl.sql
?? p0_1_v1_inventory_and_hardcoding_audit.md
?? pg_v2_control_plane_ddl.sql
```

> 说明：`git status` 显示 `docs/v2_p0/reviews/` 为未跟踪新目录中的文件，Git 默认把未跟踪目录折叠显示；`cd` 及 4 份根目录重复文件为本轮之前已存在的未跟踪文件，本轮未触碰、未删除。`git status --short --untracked-files=all` 可逐文件复核。

## 2. 对照 RFC 与 Doris/PG DDL 的逐项核对结果

| 核对项 | 结果 | 证据 |
| :--- | :--- | :--- |
| 规格引用的 Doris/PG 表与视图存在性 | 通过（17 张表/视图全部命中，缺失 0） | 校验脚本 `missing_tables: []` |
| 规格引用的限定列存在性 | 通过（`qualified_col_missing: []`；唯一有意缺口 `dwd_scm_item_master.plan_mode` 已列入 E-02 白名单） | 校验脚本输出 |
| 未解释标识符数量 | 0（74 个反引号 snake 标识符经白名单核对，无未解释项） | 校验脚本 `unknown_unexplained_tokens: []` |
| 枚举一致性 | 通过（7 个关键枚举全部出现在 Doris DDL） | `enum_missing_in_ddl: []` |
| GS-01–GS-07 覆盖 | 通过（7/7 出现，且每行均有 RFC 条款引用） | `gs_missing: [] | gs_without_rfc: []` |
| 禁用晦涩词 | 0 命中 | `banned_hits: []` |
| DDL 勘误清单 | 18 项（E-01–E-18），全部只做映射说明，未改 DDL | 规格 §12 |
| 算术自审（路由行数/BOM/发运/OTIF/库存/产能/GS-02） | 14 项全部通过 | 下方原始输出 |
| 是否触碰前端/导出样式/视觉回归 | 否（S1 为纯 Markdown 规格，不触发 VRT 前后截图） | 文件清单 |

## 3. 实际运行命令与原始输出（退出码 0）

执行命令（临时校验脚本位于会话工作区，不随仓库提交，避免污染项目目录）：

```
python "C:\Users\zw\AppData\Local\Doubao\User Data\Profile 2\.doubao\agent_mode\workspace\.sessions\38463122224840962\agents\m_0cwT0Lwvsa3\check_p0_3_s1.py"; Write-Output ("EXIT=" + $LASTEXITCODE)
```

原始输出：

```
== PARSED TABLES ==
{"dwd_scm_item_master": 13, "dwd_scm_bom_routing": 14, "dwd_scm_sales_order": 18, "dwd_scm_shipment_daily": 10, "dwd_scm_inventory_batch": 12, "dwd_scm_supply_in_transit": 11, "dwd_scm_exception_event": 14, "dws_scm_inventory_available": 11, "dws_scm_line_capacity_daily": 10, "v_sem_net_requirement_input": 0, "v_sem_kpi_comparison_base": 0, "cfg_control_plane_versions": 12, "cfg_business_dictionary": 14, "ai_experience_rules": 18, "scm_plan_runs": 14, "scm_plan_scenarios": 13, "scm_work_order_packages": 11}
missing_tables: []
qualified_col_missing: []
unknown_unexplained_tokens: []
banned_hits: []
gs_missing: [] | gs_without_rfc: []
enum_missing_in_ddl: []
== ARITHMETIC SELF-CHECK ==
OK  bom_routing_rows: actual=33 expected=33
OK  shipment_rows: actual=120 expected=120
OK  otif_v1_30d: actual=0.9000 expected=0.9000
OK  otif_v2_30d: actual=0.8750 expected=0.8750
OK  otif_delta: actual=-0.0250 expected=-0.0250
OK  inventory_FG-MTS-01: actual=(240, 160, 40, 40) expected=(240, 160, 40, 40)
OK  inventory_FG-MTS-02: actual=(95, 80, 15, 0) expected=(95, 80, 15, 0)
OK  inventory_FG-MTS-03: actual=(300, 300, 0, 0) expected=(300, 300, 0, 0)
OK  inventory_FG-MTS-04: actual=(100, 100, 0, 0) expected=(100, 100, 0, 0)
OK  inventory_FG-MTO-01: actual=(60, 60, 0, 0) expected=(60, 60, 0, 0)
OK  capacity_rows: actual=42 expected=42
OK  LN02_0108_net_hours: actual=4.4000 expected=4.40
OK  GS02_gross: actual=200 expected=200
OK  GS02_production: actual=120 expected=120
FINAL_RESULT: PASS
EXIT=0
```

## 4. 自审清单（逐项）

- [x] 范围：1 工厂 × 2 周（14 天）× 6 个成品 SKU（4 MTS + 2 MTO，符合 5–8 个）+ 4 个原料 × 3 条产线，已冻结
- [x] 30 天历史发运窗口覆盖 GS-07 预览需求，且日预测可整除为常量
- [x] 物理表/列/枚举全部来自 DDL；RFC 差异登记在 §12 勘误清单，未擅自修改 DDL
- [x] 预测、毛需求、净需求、库存守恒、安全库存、临期与质检、产能与换型、KPI、三方案目标均给出确定性公式与舍入规则
- [x] MTO 预测权重 = 0、有效安全库存 = 0 已明确；`FG-MTS-02` 切换为 GS-02 对象
- [x] 利润槽位恒 `NULL`，无编造利润数字
- [x] 7 个 GS 全部具备 ≥3 条机器可断言描述，精确数值留待 S3 手算锁定后由 S4 固化
- [x] 缺失：无（但见下方待确认假设）

## 5. 对抗评审员发现的问题、边界风险与待确认问题

**已在本轮修复并关闭的 4 项**：R-01 概率措辞改为确定性断言；R-02 方案 B 与 GS-06 经验规则逻辑冲突（已改为仅 KA 强制按期、A/B/C 可延期，并补 GS-06 前后对照断言）；R-03 §7.2 原料效期表述矛盾（已改）；R-04 计划期 OTIF 与 GS-07 历史 OTIF 口径混淆（已补衔接说明）。完整记录见 `docs/v2_p0/reviews/P0_3_Reviewer_Report.md`。

**未关闭、需在后续步骤验证或请您确认的事项**：

| 编号 | 事项 | 影响 | 处理建议 |
| :--- | :--- | :--- | :--- |
| RR-01 | GS-03 紧急插单 120 箱 / 2027-01-06 交期的产能可行性 S1 未做排程验证 | 若不可行需回退 S1 调数 | S3 手算验证；不可行时回 S1 修订，不私自改数 |
| RR-02 | GS-04 停机窗口 `FG-MTS-01` 无替代路线，需靠预排/延期消化 | 影响三方案 KPI 差异是否显著 | S3 验证三方案可行且 KPI 可区分 |
| RR-03 | GS-05 原料库存数量 S1 只冻结约束未冻结数值 | 可能无法同时满足基线与缺口约束 | S2 必须跑通约束校验，否则回退 S1 |
| RR-04 | 假设 A-03：MTS 毛需求 = `max(预测, 在手订单)` 是否即 RFC「预测+在手大值」原意 | 若原意为相加，净需求公式变化 | 请您确认；无异议则按 max 进入 S2 |
| RR-05 | 假设 A-04：MTO 有效安全库存强制 = 0（`FG-MTS-02` 切换后主档 80 不生效） | 影响 GS-02 产出 120 箱预期 | 请您确认 |
| RR-06 | 假设 A-02：当日完工当日可用（日桶） | P2 升级到班次时点需另立真值版本 | 记录在案 |
| RR-07 | `oee_factor` 无 DWS 落列，靠控制面派生 | P1 同步任务若公式不同会漂移 | P1 加逐行对账断言 |
| RR-08 | 18 项 DDL 勘误尚未进入代码兜底或正式修订 | P1/P2 开工前需定处置 | 后续阶段逐项裁决 |

## 6. 请用户审核

1. 是否通过 S1 规格，批准进入 **S2（Worker-A 生成基线夹具 CSV/JSON + manifest）**；
2. 请确认 RR-04（`max` 口径）与 RR-05（MTO 安全库存归零）两项假设；如无回复，默认按现规格冻结执行。

> 本轮未执行 git commit / push，等待您审核 S1 后按约定处理。

---

# S2 自审与对抗评审报告 — 基线夹具生成

| 项目 | 内容 |
| :--- | :--- |
| 阶段 | P0-3 / S2：基线夹具 CSV/JSON + manifest + 约束校验 |
| 日期 | 2027-01-01 |
| 状态 | 已完成自审与对抗评审，**等待用户审核确认后进入 S3** |
| 角色模式 | 单会话串行分片（Worker-A → Reviewer 独立重读视角），未虚构并发日志 |

## S2-1. 专员分工与改动文件清单

| 角色 | 本轮动作 | 写入文件 | 越权检查 |
| :--- | :--- | :--- | :--- |
| Lead | 回补 S1 规格勘误（v1.0.0 → v1.0.1）、汇总本报告 | `docs/v2_p0/P0_3_Golden_Dataset_Spec.md`（更新）、`docs/v2_p0/reviews/P0_3_Gate_Report.md` | 未改 `infra/` DDL、未改任何已跟踪业务代码 |
| Worker-A（数据与契约） | 生成 12 个基线数据夹具、`manifest.json`、`README.md` | `backend/tests/v2_golden/fixtures/` 下 14 个文件（9 个 Doris CSV + 3 个 PG JSON + `manifest.json` + `README.md`） | 仅写 `fixtures/**`，未触碰其他目录 |
| Worker-B（求解与公式） | 本轮未参与（S3 启动） | 无 | 符合 |
| Worker-C（前端） | P0-3 全程不参与 | 无 | 符合 |
| Reviewer（独立对抗评审） | 从磁盘重读规格与夹具、核对 DDL 列序、复算库存/产能/齐套、检查假设边界 | `docs/v2_p0/reviews/P0_3_Reviewer_Report.md`（追加 S2 节） | 只读夹具与 DDL，只写本报告 |

新增/更新文件（`git status --short --untracked-files=all` 过滤 `v2_golden|v2_p0` 实际输出）：

```
?? backend/tests/v2_golden/fixtures/README.md
?? backend/tests/v2_golden/fixtures/dwd_scm_bom_routing.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_exception_event.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_inventory_batch.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_item_master.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_sales_order.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_shipment_daily.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_supply_in_transit.csv
?? backend/tests/v2_golden/fixtures/dws_scm_inventory_available.csv
?? backend/tests/v2_golden/fixtures/dws_scm_line_capacity_daily.csv
?? backend/tests/v2_golden/fixtures/manifest.json
?? backend/tests/v2_golden/fixtures/pg_ai_experience_rules.json
?? backend/tests/v2_golden/fixtures/pg_cfg_business_dictionary.json
?? backend/tests/v2_golden/fixtures/pg_cfg_control_plane_versions.json
?? docs/v2_p0/P0_3_Golden_Dataset_Spec.md
?? docs/v2_p0/reviews/P0_3_Gate_Report.md
?? docs/v2_p0/reviews/P0_3_Reviewer_Report.md
```

> `infra/` 与 `backend/app/` 无任何改动；`docs/v2_p0/P0_3_Golden_Dataset_Spec.md` 为未跟踪新文件（S1 产出），本轮以 v1.0.1 更新，变更见 S2-2 表。

## S2-2. 规格 v1.0.1 勘误回补（S2 数据落地时发现的 S1 内部不一致）

| 编号 | 发现 | 处置（不改任何业务口径与数量） |
| :--- | :--- | :--- |
| E-S2-01 | `B-RM01-2606` 原 `mfg_date=2026-12-31` + `shelf_life_days=5` 应为 2027-01-05，而规格写 `expiry_date=2027-01-06`，相差 1 天 | `mfg_date` 修正为 `2027-01-01`，`expiry_date` 保持 `2027-01-06`；`on_hand_qty=600`、批次号、事件参数全部不变 |
| E-S2-02 | §7.1 部分成品批次 `mfg_date + shelf_life_days` 与 `expiry_date` 相差 1~2 天（如 M01-A 26-12-29+21≠27-01-18） | 仅将 9 个成品批次 `mfg_date` 对齐为 `expiry_date − shelf_life_days`；`on_hand_qty`、`qc_status`、`expiry_date` 全部不变 |
| E-S2-03 | DDL 在途表无批次/效期列，但 S2 需要明确到货如何参与齐套 | 规格 §13 增补 A-10（在途按 ETA 当日可用、不建模批次效期）与 A-11（原料在库批次 FEFO、allocated=0） |
| E-S2-04 | 规格 §11.1 文件清单漏列 `fixtures/README.md` | 补入清单；README 按 §7.2 要求列原料批次与在途逐行明细 |

## S2-3. 对照 RFC / DDL 契约的逐项核对结果

| 核对项 | 结果 | 证据 |
| :--- | :--- | :--- |
| 9 个 Doris CSV 表头与 DDL 列名、列序 100% 一致 | 通过（errors=0） | 校验脚本；表头逐一比对 `parse_doris_cols` |
| 主键/唯一键无重复；`tenant_id` 全部 `T_GD01` | 通过 | 校验脚本 |
| 质检查询/订单/在途枚举合法；物料主档 `item_type` 合法 | 通过 | 校验脚本 |
| 外键：物料、产线、客户、仓库引用全部存在 | 通过 | 校验脚本（LINES 载荷 3 条产线、4 客户、2 仓） |
| PG JSON 字段与 PG DDL 列完全一致（4/6/1 行） | 通过 | 校验脚本 `PG_JSON_KEYS` |
| `dws_scm_inventory_available` 9 行与 DWD 批次重算一致且逐行守恒 | 通过 | 校验脚本；同 §S2-4 |
| `dws_scm_line_capacity_daily` 42 行，按 OEE 派生公式逐行校验 | 通过（`LN-02 2027-01-08` 净 4.40h；周日 0） | 校验脚本 |
| 基线 14 天净需求工单齐套（4 个原料 100% 齐套、无阻塞） | 通过（RM-01 基线无短缺，期末剩 3.34 kg） | 校验脚本；S3 将锁正式排程 |
| 扣 `B-RM01-2606` 600 kg 后至少 1 张阻塞工单 | 通过（RM-01 在 2027-01-08 短缺 `580.86 kg`） | 校验脚本 |
| 去掉 `PO-2601` 单条在途即短缺（齐套必需） | 通过（01-07 短 1636.74 kg、01-08 短 1361.70 kg） | 校验脚本 |
| `manifest.json` 行数、字节、sha256 与 12 个数据文件一致 | 通过 | 校验脚本 |
| 规格 S1 校验器在 v1.0.1 更新后仍 PASS | 通过（`FINAL_RESULT: PASS`，exit 0） | 校验脚本 |
| 禁用晦涩词扫描（规格 + 夹具） | 0 命中 | Select-String 计数 0 |
| 是否触碰前端/导出样式/视觉回归 | 否（S2 只写 CSV/JSON/Markdown） | 文件清单 |

## S2-4. 实际运行命令与原始输出（退出码 0）

命令（临时校验脚本位于会话工作区，不入库）：

```
python "C:\Users\zw\AppData\Local\Doubao\User Data\Profile 2\.doubao\agent_mode\workspace\.sessions\38463122224840962\agents\m_0cwT0Lwvsa3\check_p0_3_s2.py"; Write-Output ("EXIT=" + $LASTEXITCODE)
```

原始输出：

```
== S2 FIXTURE CONTRACT VALIDATION ==
files checked: 12
baseline WOs per day:
  2027-01-04 [('FG-MTS-02', '15.0000'), ('FG-MTS-04', '25.0000')]
  2027-01-05 [('FG-MTS-02', '15.0000'), ('FG-MTS-03', '110.0000'), ('FG-MTS-04', '25.0000')]
  2027-01-06 [('FG-MTS-01', '60.0000'), ('FG-MTS-02', '15.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000')]
  2027-01-07 [('FG-MTS-01', '20.0000'), ('FG-MTS-02', '15.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000'), ('FG-MTO-02', '240.0000')]
  2027-01-08 [('FG-MTS-01', '20.0000'), ('FG-MTS-02', '15.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000'), ('FG-MTO-01', '240.0000')]
  2027-01-09 [('FG-MTS-01', '20.0000'), ('FG-MTS-02', '45.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000')]
  2027-01-10 [('FG-MTS-01', '20.0000'), ('FG-MTS-02', '15.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000')]
  2027-01-11 [('FG-MTS-01', '60.0000'), ('FG-MTS-02', '15.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000')]
  2027-01-12 [('FG-MTS-01', '20.0000'), ('FG-MTS-02', '15.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000'), ('FG-MTO-01', '180.0000')]
  2027-01-13 [('FG-MTS-01', '20.0000'), ('FG-MTS-02', '15.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '75.0000')]
  2027-01-14 [('FG-MTS-01', '20.0000'), ('FG-MTS-02', '15.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000'), ('FG-MTO-02', '140.0000')]
  2027-01-15 [('FG-MTS-01', '20.0000'), ('FG-MTS-02', '155.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000')]
  2027-01-16 [('FG-MTS-01', '20.0000'), ('FG-MTS-02', '15.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000')]
  2027-01-17 [('FG-MTS-01', '20.0000'), ('FG-MTS-02', '15.0000'), ('FG-MTS-03', '40.0000'), ('FG-MTS-04', '25.0000')]
RM-01 baseline shortages: []
RM-01 reject B-RM01-2606 shortages: [('2027-01-08', '580.86000000000000')]
RM-01 drop PO-2601 shortages: [('2027-01-07', '1636.74000000000000'), ('2027-01-08', '1361.70000000000000')]
RM-01 no transit shortages (first 3): [('2027-01-07', '1636.74000000000000'), ('2027-01-08', '1361.70000000000000'), ('2027-01-09', '553.86000000000000')]
ERRORS: 0
FINAL_RESULT: PASS
EXIT=0
```

生成脚本首次运行输出（文件数/行数/sha256 前 12 位，exit 0）：

```
WROTE 12 data files
dwd_scm_bom_routing.csv: rows=33 bytes=3594 sha256=a4c81071f030
dwd_scm_exception_event.csv: rows=0 bytes=184 sha256=30c73e783ff2
dwd_scm_inventory_batch.csv: rows=16 bytes=1911 sha256=208201802524
dwd_scm_item_master.csv: rows=10 bytes=1217 sha256=174b233a64dc
dwd_scm_sales_order.csv: rows=10 bytes=1659 sha256=0b7b2d0fc561
dwd_scm_shipment_daily.csv: rows=120 bytes=10443 sha256=82a9c69bdd25
dwd_scm_supply_in_transit.csv: rows=7 bytes=781 sha256=b90a458e6b39
dws_scm_inventory_available.csv: rows=9 bytes=1014 sha256=936398fae369
dws_scm_line_capacity_daily.csv: rows=42 bytes=3229 sha256=e37bba434f86
pg_ai_experience_rules.json: rows=1 bytes=865 sha256=7cd430709239
pg_cfg_business_dictionary.json: rows=6 bytes=4947 sha256=e840a3f94d34
pg_cfg_control_plane_versions.json: rows=4 bytes=3736 sha256=69a2e9954331
{"dwd_scm_item_master": 10, "dwd_scm_bom_routing": 33, "dwd_scm_sales_order": 10, "dwd_scm_shipment_daily": 120, "dwd_scm_inventory_batch": 16, "dwd_scm_supply_in_transit": 7, "dwd_scm_exception_event": 0, "dws_scm_inventory_available": 9, "dws_scm_line_capacity_daily": 42}
EXIT=0
```

S1 规格校验器复跑（规格更新为 v1.0.1 后）：`FINAL_RESULT: PASS`，`S1_EXIT=0`。禁用晦涩词扫描（规格 + 夹具）：`0` 命中。

## S2-5. 对抗评审员发现的边界风险与待确认问题

详见 `docs/v2_p0/reviews/P0_3_Reviewer_Report.md` 的 S2 节，摘要：

| 编号 | 事项 | 影响与处理 |
| :--- | :--- | :--- |
| RR-09 | **S2 齐套校验以「逐日净需求工单」为需求日期**；容量预览显示按同日 JIT 排产有 **11 个产线-日超产能**（含两个周日与 `LN-03` 240 箱工单日 12.67h>6h 等），S3 必须预排/调序 | 预排会把部分原料需求提前，S3 锁排程后必须重新做原料齐套校验；若因提前领料出现短缺，需回 S1/S2 调库存或在途并说明，不得私改断言 |
| RR-10 | GS-03 紧急插单、GS-04 停机窗口、GS-05 三个重排方案的可行性与 KPI 差异 S2 未做排程求解 | S3 手算验证；不可行回 S1 调数 |
| RR-11 | 在途到货不建模批次效期（A-10），而 `RM-01` 保质期只有 5 天 | P1/P2 必须沿用 A-10 口径，或在数仓补在途效期列后另立夹具版本 |
| RR-12 | `dwd_scm_inventory_batch.csv` 实际 16 行（≥13 满足规格），README 已列 16 行明细；`manifest.json` 目前只被临时脚本校验，尚未成为仓库内测试 | S5 由 Worker-B 将校验固化为 `test_p0_3_golden_truth.py` 棘轮 |
| RR-13 | S1 规格 v1.0.1 的 `mfg_date` 修正属规格变更，虽不影响数量与效期/库存分桶，但应让用户知悉 | 已在 S2-2 列明，等待用户审核确认 |

## S2-6. 请用户审核

1. 是否通过 S2，并确认 S1 规格 v1.0.1 的 `mfg_date` 对齐与 A-10/A-11 假设；
2. 通过后启动 **S3（Worker-B 产出 `data/v2_golden/SCM_v2_Golden_Dataset.xlsx` 手算真值表：基线排程、库存守恒、产能负荷、KPI、GS-03/04/05 三方案）**。

> 本轮未执行 git commit / push，等待您审核 S2 后按约定处理。

---

# S3 自审与对抗评审报告 — Excel 手算真值表与三方案

| 项目 | 内容 |
| :--- | :--- |
| 阶段 | P0-3 / S3：`data/v2_golden/SCM_v2_Golden_Dataset.xlsx` 手算真值表（基线排程、库存守恒、产能负荷、KPI、GS-03/04/05 三方案） |
| 日期 | 2027-01-01 |
| 状态 | 已完成自审与对抗评审，**等待用户审核确认后进入 S4** |
| 角色模式 | 单会话串行分片（Worker-A 夹具复核 + Worker-B 求解公式 + Reviewer 独立重读），未虚构并发日志 |

## S3-1. 专员分工与改动文件清单

| 角色 | 本轮动作 | 写入/更新文件 | 越权检查 |
| :--- | :--- | :--- | :--- |
| Worker-B（求解与公式） | 设计并验证 10 个可行排程（基线 + GS-03/04/05 各 A/B/C）；生成 15 个 Sheet、2370 个公式单元格的 Excel 真值表；用本机 Excel COM `CalculateFull` 重算并保存缓存值 | `data/v2_golden/SCM_v2_Golden_Dataset.xlsx`（83,433 字节） | 仅写 `data/v2_golden/`，未动 DDL、业务代码、夹具 |
| Worker-A（数据与契约） | S3 复核发现 S2 在途 ETA 无法支撑可行排程的提前领料，按 S1 §7.2 约束修订在途（见 S3-2），重新生成夹具并复验 | `backend/tests/v2_golden/fixtures/dwd_scm_supply_in_transit.csv`、`dws_scm_inventory_available.csv`、`manifest.json`、`README.md` | 仅写 `fixtures/**`，未改 DDL/代码 |
| Lead | 汇总本报告、更新审核记录 | `docs/v2_p0/reviews/P0_3_Gate_Report.md` | 未改规格口径、未改代码/数据 |
| Worker-C（前端） | P0-3 全程不参与 | 无 | 符合 |
| Reviewer（独立对抗评审） | 从磁盘重读工作簿与夹具；用独立引擎复算比对；扫描公式错误；导出 S20/S22 PDF 做版面预览；复核夹具修订影响 | `docs/v2_p0/reviews/P0_3_Reviewer_Report.md`（追加 S3 节） | 只读代码/数据，只写报告 |

`git status --short --untracked-files=all` 新增/更新（过滤 `v2_golden|v2_p0`）：

```
?? backend/tests/v2_golden/fixtures/README.md
?? backend/tests/v2_golden/fixtures/dwd_scm_bom_routing.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_exception_event.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_inventory_batch.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_item_master.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_sales_order.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_shipment_daily.csv
?? backend/tests/v2_golden/fixtures/dwd_scm_supply_in_transit.csv
?? backend/tests/v2_golden/fixtures/dws_scm_inventory_available.csv
?? backend/tests/v2_golden/fixtures/dws_scm_line_capacity_daily.csv
?? backend/tests/v2_golden/fixtures/manifest.json
?? backend/tests/v2_golden/fixtures/pg_ai_experience_rules.json
?? backend/tests/v2_golden/fixtures/pg_cfg_business_dictionary.json
?? backend/tests/v2_golden/fixtures/pg_cfg_control_plane_versions.json
?? docs/v2_p0/P0_3_Golden_Dataset_Spec.md
?? docs/v2_p0/reviews/P0_3_Gate_Report.md
?? docs/v2_p0/reviews/P0_3_Reviewer_Report.md
?? data/v2_golden/SCM_v2_Golden_Dataset.xlsx
```

> `infra/` 与 `backend/app/` 仍无任何改动；所有文件均为未跟踪新产出（S1/S2 尚未 commit）。

## S3-2. S2 夹具复核修订（RR-09 真实触发，需你追认）

S2 时的齐套校验以「逐日净需求同日生产」为需求日期；S3 为满足产能/Sunday/停机约束必须预排与集中批量，导致 RM-01/RM-02/RM-03/RM-04 需求前移，原 S2 在途 ETA 过晚出现短缺。按 S1 §7.2「在途到货须早于对应需求日、基线齐套必须依赖至少 1 条在途」调整在途（**只改 ETA 与 RM-01/03/04 少量余量，不改数量口径/主数据/订单/库存/价格**）：

| 单据 | 变更前 | 变更后 |
| :--- | :--- | :--- |
| `PO-2601`（RM-01，3000） | ETA 2027-01-06 | ETA **2027-01-05** |
| `PO-2602`（RM-01，2800） | ETA 2027-01-09 | ETA **2027-01-07** |
| `PO-2603`（RM-01，3000） | ETA 2027-01-13 | ETA **2027-01-09** |
| `PO-2604`（RM-01） | 1200，ETA 2027-01-15 | **1550**，ETA **2027-01-12** |
| `PO-2605`（RM-02，250） | ETA 2027-01-11 | ETA **2027-01-08** |
| `PO-2606`（RM-03） | 800，ETA 2027-01-11 | **900**，ETA **2027-01-07** |
| `PO-2607`（RM-04） | 1100，ETA 2027-01-11 | **1200**，ETA **2027-01-08** |

连带更新：`dws_scm_inventory_available.in_transit_7d_qty`（RM-01 5800→**8800**、RM-02 250、RM-03 800→**900**、RM-04 1100→**1200**）；`fixtures/README.md` 在途表/齐套结论/变更记录；`manifest.json` 重新生成（统一 LF 换行后最终 sha256：`dwd_scm_supply_in_transit.csv` = `e2216a4d4921…`、`dws_scm_inventory_available.csv` = `3d4abc1ad460…`；3 个 PG JSON 因 CRLF→LF 换行规范化哈希同步刷新为 `b47d1ff97307…`/`e34002232add…`/`13b690dc08d7…`；其余 7 个 CSV 哈希未变）。

复验结果：S2 校验器仍 `FINAL_RESULT: PASS` / exit 0（基线逐日净需求无短缺；扣 `B-RM01-2606` 后 2027-01-17 短缺 229.08kg；去掉 `PO-2601` 后出现 5 天短缺）；S1 规格校验器仍 `PASS` / exit 0。

## S3-3. 工作簿交付内容（15 个 Sheet）

| Sheet | 内容 | 关键公式/结果 |
| :--- | :--- | :--- |
| `S00_README` | 说明、Sheet 索引、冻结口径摘要 | 黄色=输入，白=公式 |
| `S01_Master` | 10 物料、6 主路线、21 行 BOM | `forecast_daily` = SUMIF(30 天发运)/30 |
| `S03b_Shipments` / `S03_Orders` | 30 天发运 120 行；在手订单 10 行（到期应交付 1475 箱） | — |
| `S04_RawSupply` | 7 个原料批次 + 7 条在途 | `usable_flag` 按 AVAILABLE+非临期判定 |
| `S06_WO` | 基线 28 张工单，含 rate、run_hours、changeover_min/h、total_hours | 换型 12 次 / 530 分钟；MTO 10 张工单 100% 关联真实订单行 |
| `S06b_WO_Materials` | 98 行工单×BOM 原料需求 | `required_qty = wo_qty × qty_per_parent × (1 + scrap_rate)` |
| `S02_Capacity` | 42 行产线日负荷 vs 净产能/加班上限 | 最大日负荷 6.80≤6.80h；基线加班 0h；违约 0 |
| `S05_NetInv` | 6 成品×14 天=84 行逐日库存守恒 | 守恒最大绝对误差 **0.00**；SS 检查失败 0 行 |
| `S08_RawKit` | 14 行批次/在途 FEFO 分配 + 56 行日需求累计核对 | 分配检查失败 0；累计核对失败 0；NG/HOLD/临期分配 0 |
| `S09_KPI` | 分 SKU 库存天数、OTIF、换型、加班 | OTIF=1.0000；总库存天数=2.30；换型 12 次/530 分钟；加班 0 |
| `S20_GS03` | 紧急插单三方案 KPI + 6 条断言 + 3 段简报 + 改动工单表 | 断言 6/6 OK |
| `S21_GS04` | 产线停机三方案 KPI + 5 条断言 + 3 段简报 + 改动工单表 | 断言 5/5 OK；停机窗口产出 0；方案 B 延期 SO-2610（CUST-A-02） |
| `S22_GS05` | 来料不合格三方案 KPI + 4 条断言 + 3 段简报 + 改动工单表 | 断言 4/4 OK；拒收批次分配 0；重排前阻塞工单 2 张 |
| `S90_Checks` | 10 个方案汇总 + 8 条基线公式钩子 + 3 场景断言汇总 | 全部方案 hard=OK（10/10）；总校验结论 **PASS** |

### 基线排程与 KPI 真值（S3 锁定）

- **基线工单 28 张**：LN-01 9 张（MTS-03 590 箱 + MTS-04 400 箱）；LN-02 9 张（MTS-01 320 + MTS-02 380）；LN-03 10 张（MTO-01 420 + MTO-02 380）；全部主路线、零加班、周日不排产。
- **换型**：12 次 / 530 分钟；**OTIF** = 1.0000；**工厂总库存天数** = 2.30 天（分 SKU：MTS-01 4.67、MTS-02 2.95、MTS-03 2.84、MTS-04 3.50、MTO-01 0.00、MTO-02 0.00）。
- **VRT**：S3 未改动任何前端页面/组件/图表/弹窗/既有 Excel 导出模板；交付物为全新工作簿，不存在「改动前」基线，不适用前后对比截图。Reviewer 用 Excel COM 将 `S20_GS03`、`S22_GS05` 导出 PDF 做版面预览，并以 openpyxl 检查表头/列宽/自动换行/公式错误（0 个 `#` 错误）。

### 三场景 KPI 真值（S3 锁定，供 S4 固化 expected）

| 场景 | 方案 | OTIF | 总库存天数 | 换型次数/分钟 | 加班h | 变动工单 | 缺口(箱) | 关键特征 |
| :--- | :--- | ---: | ---: | :---: | ---: | ---: | ---: | :--- |
| GS-03 插单 | A 保交期 | 1.0000 | 2.20 | 12 / 530 | 1.60 | 2 | 0 | SO-2611 按期；1/6 加班 1.6h |
| GS-03 | B 控成本换型 | 0.8746 | 2.34 | 12 / 530 | 0.00 | 11 | 200 | 顺延 SO-2606、SO-2610 |
| GS-03 | C 平衡 | 1.0000 | 2.20 | 12 / 530 | 0.00 | 11 | 0 | 全部按期、无加班 |
| GS-04 停机 | A 保交期 | 1.0000 | 2.30 | 12 / 530 | 0.35 | 2 | 0 | 1/7 的 90 箱前移到 1/5 |
| GS-04 | B 控成本换型 | 0.8949 | 2.42 | 11 / 485 | 0.00 | 9 | 155 | 顺延 SO-2610（CUST-A-02）；GS-06 前提 |
| GS-04 | C 平衡 | 1.0000 | 2.30 | 12 / 530 | 0.00 | 9 | 0 | 全部按期、无加班、不加换型 |
| GS-05 质检 | A 保交期 | 0.9492 | 2.34 | 12 / 530 | 0.00 | 1 | 75 | 顺延 SO-2608（C 类 75 箱） |
| GS-05 | B 控成本换型 | 0.8542 | 2.47 | 10 / 460 | 0.00 | 3 | 215 | 顺延 SO-2608、SO-2604；少 2 次换型 |
| GS-05 | C 平衡 | 0.9288 | 2.36 | 12 / 530 | 0.00 | 2 | 105 | 顺延 SO-2606、SO-2609 |

GS-05 重排前阻塞工单（Excel `S22_GS05` A2 已写明）：`LN-01 / 2027-01-13 / FG-MTS-04 93 箱` 缺 RM-01 110.32kg；`LN-02 / 2027-01-13 / FG-MTS-02 25 箱` 缺 RM-01 61.20kg；当日合计缺口 171.52kg（按产线顺序 LN-01→LN-02 分配，总缺口固定）。

## S3-4. 对照 RFC / DDL 契约逐项核对

| 核对项 | 结果 | 证据 |
| :--- | :--- | :--- |
| 工作簿 Sheet 数 / 公式数 / 公式错误 | 15 Sheet、2370 公式、`#` 错误 0 | 校验脚本；Excel COM 重算保存后读取 |
| 基线逐日库存守恒（84 行）最大误差 | 0.0000 | `S05_NetInv!L` 与独立引擎复算 |
| 安全库存检查失败行 / 产能超限行 / 基线加班 | 0 行 / 0 行 / 0h | `S05!M`、`S02!K`、`S09!B20` |
| 停机窗口排产（GS-04 三方案） | 均 = 0 箱 | `S21_GS04` KPI 行 & 断言 GS04-1 |
| NG/HOLD/临期批次分配 | 拒收批次三方案分配 0；S08 批次分配检查失败 0 | `S22_GS05` 断言 GS05-1；`S08!J` |
| MTO 工单 100% 关联真实订单行 | 10/10 张 MTO 工单 `mto_link_check=OK`；订单号均可解析且数量合计=工单数量 | `S06_WO!M` + 校验脚本 |
| Excel 重算值 vs 独立 Python 引擎复算值最大偏差 | **0.0000**（84 行库存 + 42 行负荷 + 基线 KPI + 9 方案 KPI） | `check_p0_3_s3.py` |
| S20/S21/S22 断言 | 6/6、5/5、4/4 全部 OK；三方案 KPI 不全相同 | 工作簿公式自动判定 & 校验脚本 |
| S90 全部方案硬约束 | 10/10 OK；总校验结论 PASS | `S90_Checks!B30` |
| 禁用晦涩词扫描（规格 + 夹具 + 工作簿文本） | 0 命中（工作簿全 Sheet 字符串扫描） | openpyxl 扫描 `hits 0` |
| 前端/导出样式 VRT | 不适用（全新工作簿、无改动前模板）；已做 PDF 版面预览 | Reviewer 报告 |
| 合同/PG JSON/夹具/S2 校验 | S2 校验器复跑 PASS / exit 0；manifest 12 文件哈希一致 | S2 校验脚本复跑 |

## S3-5. 实际运行命令与原始输出（退出码 0）

命令 1（生成工作簿并用本机 Excel COM 全量重算保存）：

```
python "...\agents\m_0cwT0Lwvsa3\generate_p0_3_workbook.py"
$xl = New-Object -ComObject Excel.Application; ... $wb = $xl.Workbooks.Open($path); $xl.CalculateFull(); $wb.Save(); ...
```

输出：

```
SAVED E:\new\data\v2_golden\SCM_v2_Golden_Dataset.xlsx
overall_cell B30
RECALC_SAVED
```

命令 2（独立复算与工作簿比对）：

```
python "...\agents\m_0cwT0Lwvsa3\check_p0_3_s3.py"; Write-Output ("EXIT=" + $LASTEXITCODE)
```

原始输出：

```
== S3 WORKBOOK VALIDATION ==
sheets: 15 ['S00_README', 'S01_Master', 'S03b_Shipments', 'S03_Orders', 'S04_RawSupply', 'S06_WO', 'S06b_WO_Materials', 'S02_Capacity', 'S05_NetInv', 'S08_RawKit', 'S09_KPI', 'S20_GS03', 'S21_GS04', 'S22_GS05', 'S90_Checks']
formula_cells: 2370 formula_errors: 0
S05 rows: 84 max conservation error: 0
WO changeovers: 12 minutes: 530 MTO linked WOs OK: 10 fail: 0
Capacity rows: 42 cap violations: 0 baseline OT rows: 0
Raw allocation rows: 14 alloc fail: 0 cumulative kit rows: 56 fail: 0
S09 baseline KPI: OTIF 1 DOS_total 2.3 CO 12 min 530 OT 0
GS-03 assertions checked: 6
GS-04 assertions checked: 5
GS-05 assertions checked: 4
S90 overall: PASS
S90 plans hard OK: 10 /10
max_abs_diff(py vs wb): 0
ERRORS: 0
FINAL_RESULT: PASS
EXIT=0
```

S1 规格校验器复跑：`FINAL_RESULT: PASS`，`S1_EXIT=0`。
S2 夹具校验器复跑（S3 修订后在途 ETA/数量与 DWS 更新）：`ERRORS: 0`，`FINAL_RESULT: PASS`，`S2_EXIT=0`。

## S3-6. 对抗评审发现的边界风险与待确认问题

详见 `P0_3_Reviewer_Report.md` S3 节，摘要：

| 编号 | 事项 | 影响/处理 |
| :--- | :--- | :--- |
| RR-14 | S2 在途修订在 S3 发生，原 S2 报告中的齐套数字（如 GS-05 在 01-08 缺 580.86kg）已被新数据取代为 2027-01-17 缺 229.08kg 等 | 请追认 S3-2 的夹具修订；S4 起以最终 ETA/数量为准，旧数字作废 |
| RR-15 | 场景 9 个方案的逐日库存/产能/齐套明细由独立 Python 引擎验证并写入 S90 汇总，**工作簿公式仅对基线做 84 行逐日全公式展开**，场景 Sheet 的 KPI 除 OTIF/DOS 为公式外其余为引擎真值静态数 | 若您要求 9 个方案也各自展开逐日公式 Sheet，可在 S4/S5 追加；当前 S3 钩子已用独立复算 diff=0 证明数值一致 |
| RR-16 | GS-05 重排前阻塞工单在「LN-01→LN-02」分配顺序下为两张（LN-01 缺 110.32kg、LN-02 缺 61.20kg）；若换分配顺序（先 LN-02 后 LN-01），被阻塞工单归属会变化，但当日总缺口 171.52kg 不变 | S4 expected 中写明分配顺序假设（按产线字典序 LN-01→LN-02） |
| RR-17 | GS-03 方案 B 按规格允许「非 KA 订单按 A→B→C 等级延期」，顺延了 A 类 SO-2610 与 B 类 SO-2606；GS-06 的前提用的是 GS-04 方案 B（顺延 CUST-A-02 的 SO-2610，明确是 A 客户） | 若业务要求 GS-03 方案 B 不得延期 A 类订单，需回 S1 调整方案 B 硬约束并重算 |
| RR-18 | GS-06 规则生效后的重跑排程、GS-07 字典预览在 S3 仅验证了公式/前置数据，未生成正式 expected | 留 S4 固化 `expected/GS-01..07.json` 与验收矩阵 |
| RR-19 | 工作簿由 openpyxl 生成后经本机 Excel 2016(x86) COM 重算；如用非 Excel 引擎打开需重算公式 | 交付即带重算缓存值；S5 棘轮测试将复核关键值 |

## S3-7. 请用户审核

1. 是否追认 S3-2 的 S2 夹具在途修订（ETA 前移 + RM-01/03/04 余量）；
2. 是否通过 S3 并批准进入 **S4（Lead 定稿 `P0_3_GS_Acceptance_Matrix.md` + Worker-B 产出 `backend/tests/v2_golden/expected/GS-01..07.json`，固化 7 大黄金场景输入、精确断言、RTM）**。

> 本轮未执行 git commit / push，等待您审核 S3 后按约定处理。
