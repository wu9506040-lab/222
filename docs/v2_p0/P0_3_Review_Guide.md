# SCM v2 P0-3 审核说明书（Review Guide）

| 文档属性 | 内容 |
| :--- | :--- |
| 文档编号 | P0-3-REVIEW-001 |
| 项目 | 产销一体智能平台（SCM v2）— P0-3 黄金数据集与 GS-01–GS-07 验收夹具 |
| 适用基线 | `repo222/main` @ `fcd9157` + P0-3-Final 收口提交（本说明书已同步） |
| 当前进度 | **P0-3 已收口（S1–S3 + P0-3-Final 完成并自验通过），等待用户审核；通过后启动 P1-1 真后端 CQRS** |
| 负责角色 | Lead / Worker-A / Worker-B / Worker-C（未参与）/ Reviewer（独立对抗评审） |
| 规格版本 | `P0-3-SPEC-001@v1.0.2` |

> 本文档写给来审核的人：先读本文件了解全貌与审核路径，再按需打开规格书、Excel 真值表、夹具与评审报告。所有数字均为合成夹具数据，不涉及真实企业数据。

---

## 1. 一句话结论

P0-3 的「1 工厂 × 14 天 × 6 个成品（4 MTS + 2 MTO）+ 4 个原料 × 3 条产线」黄金数据集、基线可行排程、库存守恒、产能负荷、KPI 以及 GS-03/04/05 各 3 套方案的手算真值已经落地；P0-3-Final 已完成路径去中文、ADR-04 默认 SOFT 规则、`fixtures/gs/`、`expected/GS-01..07.json`、`verify_golden_kit.py`（**537 项校验、exit 0**）与 S09/S90 VRT 截图。工作簿 2370 个公式经 Excel 重算后 `S90_Checks!B30 = PASS`，与独立 Python 引擎复算的最大绝对偏差为 `0.0000`。

---

## 2. 推荐审核顺序（10 分钟版）

1. **本文档 §1–§7**：了解范围、口径、KPI 真值与三方案结论。
2. **`data/v2_golden/SCM_v2_Golden_Dataset.xlsx`**：
   - 先看 `S00_README`（Sheet 索引与冻结口径）；
   - 看 `S09_KPI`（基线 KPI）与 `S05_NetInv`（84 行逐日库存守恒）；
   - 看 `S20_GS03`、`S21_GS04`、`S22_GS05`（三方案 KPI、Excel 公式断言、四段式白话简报、改动工单明细）；
   - 最后看 `S90_Checks!B30`：应显示 **PASS**，`B16:B29` 全为 OK。
3. **`docs/v2_p0/P0_3_Golden_Dataset_Spec.md`**：需要核对契约/公式/勘误时再查。
4. **`docs/v2_p0/reviews/`**：`P0_3_Gate_Report.md`、`P0_3_Reviewer_Report.md`（S1–S3 历史）与 **`P0_3_Final_Report.md`**（P0-3-Final 自审与独立对抗评审，含 VRT 核验与原始输出）。
5. **`backend/tests/v2_golden/fixtures/README.md`** 与 `manifest.json`：查看原料批次/在途逐行明细、哈希与两条经验规则说明（`EXP-DEFAULT-SOFT-01` 默认 SOFT、`EXP-GS06-R01` 人工升格 HARD 特例）。
6. **一键对账**：`python backend/tests/v2_golden/verify_golden_kit.py`（退出码应为 0）；VRT 截图见 `docs/v2_p0/vrt/`。

> 打开 Excel 若公式无缓存值，请按 `Ctrl+Alt+F9` 全量重算（本文件已用本机 Excel 2016 COM 重算并保存缓存值）。请勿修改 `infra/` 下两份 DDL。

---

## 3. 交付物清单（本次提交范围）

| 路径 | 角色/步骤 | 说明 |
| :--- | :--- | :--- |
| `docs/v2_p0/P0_3_Review_Guide.md` | Lead | 本审核说明书 |
| `docs/v2_p0/P0_3_Golden_Dataset_Spec.md` | Lead / S1（v1.0.1） | 数据集规格书：范围、主数据、BOM/工艺、控制面、公式口径、三方案目标、GS-01–07 概要、18 项 DDL 勘误映射 |
| `docs/v2_p0/reviews/P0_3_Gate_Report.md` | Lead | S1/S2/S3 自审与对抗评审报告（分工、契约核对、实际命令与原始输出、遗留风险） |
| `docs/v2_p0/reviews/P0_3_Reviewer_Report.md` | Reviewer | 独立对抗评审报告（从磁盘重读文件，逐项挑刺记录） |
| `backend/tests/v2_golden/fixtures/README.md` | Worker-A | 夹具说明、原料批次/在途逐行明细、齐套验证结论、变更记录 |
| `backend/tests/v2_golden/fixtures/manifest.json` | Worker-A | 12 个数据夹具的行数、字节数、sha256 |
| `backend/tests/v2_golden/fixtures/dwd_scm_*.csv`、`dws_scm_*.csv`、`pg_*.json` | Worker-A / S2（S3 复核修订） | 9 个 Doris 表 CSV（按 DDL 列序）+ 3 个 PG 控制面/字典/经验 JSON |
| `data/v2_golden/SCM_v2_Golden_Dataset.xlsx` | Worker-B / S3 | 15 个 Sheet、2370 个公式的 Excel 手算真值表（已从旧中文路径迁移；VRT 修复两表列宽截断） |
| `backend/tests/v2_golden/fixtures/gs/` | Worker-A / P0-3-Final | 仅 GS-03/04/05 三个异常事件覆盖层（3 CSV + 3 overlay JSON） |
| `backend/tests/v2_golden/expected/GS-01..07.json` | Worker-B / P0-3-Final | 7 大黄金场景精简机器断言（含精确 KPI/规则/字典试算） |
| `backend/tests/v2_golden/verify_golden_kit.py` | Worker-B / P0-3-Final | 一键校验器（Doris/PG 契约、manifest、DWS/产能、规则、GS 覆盖层、expected、Excel 缓存值） |
| `docs/v2_p0/reviews/P0_3_Final_Report.md` | Lead / Reviewer / P0-3-Final | P0-3-Final 自审与对抗评审报告 |
| `docs/v2_p0/vrt/` | Reviewer / P0-3-Final | `S09_KPI`、`S90_Checks` 改动前/后 4 张 PNG 截图 |

**不在本次提交范围（原本已存在于工作区）**：仓库根目录未跟踪的 `cd`（0 字节误建文件）与 `docker-compose.doris.yml`、`doris_v2_init_ddl.sql`、`p0_1_v1_inventory_and_hardcoding_audit.md`、`pg_v2_control_plane_ddl.sql`（均为 `infra/`、`docs/v2_p0/` 权威文件的旧副本，未纳入提交，避免混淆）。

---

## 4. 架构红线自查（对照 RFC）

| 红线 | 本项目的落实方式 |
| :--- | :--- |
| CQRS（Doris 只读事实、PG 控制面） | 夹具只覆盖 Doris 7 DWD + 2 DWS；`plan_mode`、OEE、班次/检修窗口、经验规则、数据字典全部落 PG JSON；未写任何 Doris 写入逻辑 |
| 控制面与执行面分离、版本化 | 控制面 4 个域（`LINES`/`SHIFTS_CALENDAR`/`CONSTRAINTS_5M1E`/`PLANNING_MODE`）均带 `version_no=1`、`effective_from=2026-12-01`；数据字典含版本与 `effective_from` |
| 神经符号分工 | 所有净需求、库存、产能、KPI 数字由确定性 Python 引擎与 Excel 公式产出；四段式白话简报只描述确定性真值，无 LLM 编造数字 |
| Phase 1 范围 | 无利润计算，`profit_amount_nullable` 恒为 `NULL（待接驾驶舱统一口径）`；无外部 ERP/MES/QMS 写入；MTS/MTO 快切；3 类异常 3 套方案；7 个演示种子脚本未触碰 |
| 术语与展示 | 规格/夹具/工作簿全文禁用晦涩词扫描 0 命中；工作簿不使用手动拖拽甘特图 |
| 零硬编码 | 业务服务与求解器代码本轮未新增；日期、SKU、产线字面量只存在于数据/文档 |

---

## 5. 已冻结的核心口径

1. **物理契约**：表名/列名/枚举以 `infra/` 的 Doris/PG DDL 为准；RFC 与 DDL 的 18 项差异（E-01–E-18）只登记在规格书 §12，未修改 DDL。
2. **时间**：历史发运 30 天 `2026-12-05`–`2027-01-03`；库存快照 `2027-01-03`；计划期 14 天 `2027-01-04`–`2027-01-17`；周日不排产（产能 0）。
3. **预测与毛需求**：MTS 日预测 = 前 30 天日均发运（20/15/40/25 箱）；MTO 预测权重 = 0。MTS 日毛需求 = `max(预测, 当日在手订单)`；MTO = 当日在手订单。MTO 有效安全库存 = 0。
4. **净需求**：`NR(t) = max(0, G(t) + SS − (期初可用 + 当日在途))`；逐日库存守恒 `期初 + 到货 + 产出 − 毛需求 = 期末`，误差必须 0。
5. **质量与效期**：非 `AVAILABLE`（`QUARANTINE/REJECTED/EXPIRED`）及临期批次（`remaining_days × 3 < shelf_life_days`）不计可用库存，分配量必须 0；可用库存定义遵循 DDL `usable_available_qty`（RFC 的 OK/HOLD/NG 已映射，见 E-01）。
6. **产能与换型**：`eff = ROUND(planned_shift_hours × oee_factor, 2)`，`net = eff − downtime_deduct_hours`，`load ≤ net + overtime_used ≤ net + overtime_cap_hours`。首单计一次换型，后续相邻同线 SKU 变化计新 SKU 的换型分钟；同 SKU 连续（含跨日）不计。基线零加班、全部主路线。
7. **KPI**：`inventory_dos_days = 期末可用库存 ÷ 周期日均毛需求`；`otif_rate = 按期足量交付数量 ÷ 到期应交付数量`（订单行不部分计分，数量加权）；计划期 OTIF 与 GS-07 历史 30 天发运 OTIF 分列，不混用。
8. **方案目标**：A 保交期（KA/A 优先，可用加班与替代路线）；B 控成本换型（仅 KA 必须按期，不加班，最小换型）；C 平衡（KA/A 按期，不加班，换型 ≤ 基线，尽量多交付 B/C）。并列时按 `sku_code`、`line_code`、`date` 字典序裁决。

---

## 6. 基线排程与 KPI 真值（S3 锁定）

- 基线 28 张工单：LN-01 9 张（MTS-03 590 + MTS-04 400 箱）；LN-02 9 张（MTS-01 320 + MTS-02 380）；LN-03 10 张（MTO-01 420 + MTO-02 380）。
- 全部采用主路线、零加班、周日不排产；最大日负荷 `6.80h ≤ 6.80h`（LN-01 1/7）。
- 换型 **12 次 / 530 分钟**；OTIF **1.0000**（1475/1475 箱）。
- 工厂总库存天数 **2.30 天**；分 SKU：MTS-01 4.67、MTS-02 2.95、MTS-03 2.84、MTS-04 3.50、MTO-01 0.00、MTO-02 0.00。
- 逐日库存守恒最大误差 **0.00**；安全库存失败行 0；原料批次分配/累计核对失败 0。
- MTO 工单 10/10 张均关联真实订单行（如 `SO-2601`、`SO-2602`、`SO-2603`、`SO-2604`），拆分数量合计等于工单数量。

### 三场景 9 个方案 KPI 真值

| 场景 | 方案 | OTIF | 总库存天数 | 换型次/分钟 | 加班 h | 变动工单 | 缺口箱 | 关键特征 |
| :--- | :--- | ---: | ---: | :---: | ---: | ---: | ---: | :--- |
| GS-03 紧急插单 | A 保交期 | 1.0000 | 2.20 | 12 / 530 | 1.60 | 2 | 0 | SO-2611 按期；1/6 加班 1.6h |
| GS-03 | B 控成本换型 | 0.8746 | 2.34 | 12 / 530 | 0.00 | 11 | 200 | 顺延 SO-2606（B 45）、SO-2610（A 155） |
| GS-03 | C 平衡 | 1.0000 | 2.20 | 12 / 530 | 0.00 | 11 | 0 | 全部按期、无加班、无新增换型 |
| GS-04 产线停机 | A 保交期 | 1.0000 | 2.30 | 12 / 530 | 0.35 | 2 | 0 | 1/7 的 90 箱 FG-MTS-01 前移到 1/5 |
| GS-04 | B 控成本换型 | 0.8949 | 2.42 | 11 / 485 | 0.00 | 9 | 155 | 顺延 SO-2610（CUST-A-02）；GS-06 前提 |
| GS-04 | C 平衡 | 1.0000 | 2.30 | 12 / 530 | 0.00 | 9 | 0 | 全部按期、无加班、换型不增 |
| GS-05 来料不合格 | A 保交期 | 0.9492 | 2.34 | 12 / 530 | 0.00 | 1 | 75 | 仅顺延 C 类 SO-2608（75 箱） |
| GS-05 | B 控成本换型 | 0.8542 | 2.47 | 10 / 460 | 0.00 | 3 | 215 | 顺延 SO-2608、SO-2604；少 2 次换型 |
| GS-05 | C 平衡 | 0.9288 | 2.36 | 12 / 530 | 0.00 | 2 | 105 | 顺延 SO-2606、SO-2609；保住 C 类订单 |

### 关键断言结果

- **GS-03**（6/6 OK）：A 的 OTIF ≥ B；B 换型次数 ≤ A；B 加班 = 0；三方案 KPI 不全相同；A 的 SO-2611 按期足量交付 120 箱；三方案硬约束 OK。
- **GS-04**（5/5 OK）：LN-02 在 1/7、1/8 三方案产出均 0；方案 B 有 1 张 CUST-A-02 订单未按期（SO-2610，GS-06 触发前提）；B 加班 = 0；三方案 KPI 不全相同；三方案硬约束 OK。
- **GS-05**（4/4 OK）：REJECTED 批次 `B-RM01-2606` 三方案分配量 0；重排前被阻塞工单 2 张；三方案 KPI 不全相同；三方案硬约束 OK。

---

## 7. 变更与版本记录（审核重点）

### 7.1 规格 v1.0.0 → v1.0.1（S2 数据落地回补）

- 修正 `B-RM01-2606` 的 `mfg_date` 为 `2027-01-01`（原 `2026-12-31 + 5 天 ≠ 2027-01-06`）；
- 按 `mfg_date + shelf_life_days = expiry_date` 对齐 §7.1 成品批次的 `mfg_date`（数量、效期、库存分桶不变）；
- 增补 A-10（在途按 ETA 当日可用，不建模到货批次效期）、A-11（原料批次 FEFO、`allocated_qty=0`）；
- 夹具清单补 `fixtures/README.md`。

### 7.2 S2 在途夹具复核修订（S3 可行排程触发，需追认）

S3 排程因产能、周日不排产、停机/插单约束需要预排，原料需求前移；按 S1 §7.2「在途 ETA 须早于需求日」调整 7 条 PO 的 ETA，并对 RM-01/03/04 留少量 GS-03 插单余量（主数据/订单/库存/价格/折扣未动）：

| 单据 | 变更前 | 变更后 |
| :--- | :--- | :--- |
| PO-2601（RM-01 3000） | ETA 2027-01-06 | ETA 2027-01-05 |
| PO-2602（RM-01 2800） | ETA 2027-01-09 | ETA 2027-01-07 |
| PO-2603（RM-01 3000） | ETA 2027-01-13 | ETA 2027-01-09 |
| PO-2604（RM-01） | 1200，ETA 2027-01-15 | 1550，ETA 2027-01-12 |
| PO-2605（RM-02 250） | ETA 2027-01-11 | ETA 2027-01-08 |
| PO-2606（RM-03） | 800，ETA 2027-01-11 | 900，ETA 2027-01-07 |
| PO-2607（RM-04） | 1100，ETA 2027-01-11 | 1200，ETA 2027-01-08 |

连带更新 `dws_scm_inventory_available.in_transit_7d_qty`（RM-01 8800、RM-02 250、RM-03 900、RM-04 1200）、`README.md`、`manifest.json`。S2 校验器复跑 exit 0：基线无短缺；扣 `B-RM01-2606` 后 2027-01-17 缺 229.08kg；去掉 `PO-2601` 后 5 天短缺。

---

## 8. 验证证据（真实命令与原始输出摘要）

完整原始输出见 `P0_3_Gate_Report.md`。关键结果：

| 校验 | 命令/工具 | 结果 |
| :--- | :--- | :--- |
| S1 规格契约检查 | `check_p0_3_s1.py` | `FINAL_RESULT: PASS`，exit 0；17 张表/视图全命中、未解释标识符 0、14 项算术自检全 OK、禁词 0 |
| S2 夹具契约与齐套检查 | `check_p0_3_s2.py` | `ERRORS: 0`、`FINAL_RESULT: PASS`，exit 0；9 CSV 表头与 DDL 列序列 100% 一致、42 行产能公式一致、14 个文件 sha256 与 manifest 一致 |
| S3 工作簿校验 | Excel COM `CalculateFull` + `check_p0_3_s3.py` | 15 Sheet、2370 公式、`#` 错误 0；基线 84 行守恒最大误差 0；产能违约 0；MTO 关联 10/10 OK；原料齐套 56/56 OK；S90 `PASS`、10/10 方案 hard=OK；`max_abs_diff(py vs wb)=0`，exit 0 |
| P0-3-Final 一键校验 | `python backend/tests/v2_golden/verify_golden_kit.py` | 输出 `VERIFY_GOLDEN_KIT: PASS (checks=537, errors=0)`，exit 0 |
| P0-3-Final VRT | Excel COM 导出 PDF → PyMuPDF 200 DPI PNG；Reviewer 逐张检查 | 修复 S09_KPI A23 标签截断与 S90_Checks 表头换行；`docs/v2_p0/vrt/S09_KPI_{before,after}.png`、`S90_Checks_{before,after}.png`；无报错值、无截断/错位 |

> 说明：S1–S3 的 `check_p0_3_s*.py` 为历史临时校验脚本；P0-3-Final 已将可复跑的校验逻辑正式固化为仓库内 `backend/tests/v2_golden/verify_golden_kit.py`（537 项检查）。

**审核时可自行复核的最小步骤**：

1. 打开 `data/v2_golden/SCM_v2_Golden_Dataset.xlsx`，按 `Ctrl+Alt+F9` 重算；查看 `S90_Checks!B30` 是否为 `PASS`；`S20_GS03`/`S21_GS04`/`S22_GS05` 的断言区是否全部 `OK`；
2. 抽查 `S05_NetInv` 任一 SKU 的 `ending = opening + production + transit − gross` 是否成立（`L` 列应为 0）；
3. 用 `backend/tests/v2_golden/fixtures/manifest.json` 中的 sha256 与对应夹具文件比对（12 个数据文件）；
4. 核对规格书 §12 的 18 项勘误映射是否符合你对 DDL 的理解。

---

## 9. 已知边界、假设与待确认问题（审核请重点关注）

| 编号 | 事项 | 现状/建议 |
| :--- | :--- | :--- |
| RR-14 | S2 在途 ETA/余量修订 | 需审核追认（见 §7.2）；原 S2 报告中部分齐套数字已被新数据取代 |
| RR-15 | 9 个场景方案未逐日全公式展开 | **用户已追认不追加**；工作簿对基线做了 84 行逐日公式联动；9 个场景方案由独立 Python 引擎复算并写入 S90（hard=OK），场景 Sheet 的 OTIF/DOS 为公式、其余 KPI 为引擎真值 |
| RR-16 | GS-05 被阻塞工单依赖分配顺序 | 按产线字典序 LN-01→LN-02：LN-01/FG-MTS-04 93 箱缺 110.32kg、LN-02/FG-MTS-02 25 箱缺 61.20kg；当日总缺口 171.52kg 固定；已在 `GS-05.json` 与 `GS-05_overlay.json` 固化该假设 |
| RR-17 | GS-03 方案 B 顺延 A 类订单 SO-2610 | 符合 §9.1「B 仅 KA 必须按期」；若业务要求 B 不得延期 A 类，需回 S1 改约束并重算 |
| RR-18 | GS-06 规则生效后重跑、GS-07 字典预览 | **已关闭**：`expected/GS-06.json` 固化 GS-04 方案 B 延期 SO-2610 → 重跑后 CUST-A-02 全按期、`EXP-GS06-R01` 出现、hit_count 0→1；`expected/GS-07.json` 固化 v1=0.9000 / v2=0.8750 / delta=-0.0250 / 逐物料值；`verify_golden_kit.py` 从发运夹具独立重算核对 |
| RR-19 | 工作簿缓存值依赖 Excel 重算 | 已用本机 Excel COM 重算保存；S5 棘轮测试将复核缓存值 vs 独立引擎 |
| A-03 / A-04 | MTS 毛需求取 `max(预测, 在手订单)`；MTO 有效安全库存 = 0 | 已在 S2 审核时按“继续”视为冻结通过；如口径有变需回 S1 修订 |
| E-01–E-18 | RFC 与 DDL 的 18 项字段/枚举/视图缺口 | 规格书 §12 逐项说明 P0-3 处理方式；均未改 DDL，P1/P2 需按清单兜底或修订 |

---

## 10. 下一步（待 P0-3-Final 审核通过后启动）

- **P1-1**：`warehouse_client.py` 双模 `doris | local` 适配层 + `seed_state.py` 在 `doris` 模式下硬阻断 7 个老演示种子脚本；随后按 CQRS 切分 11 个 Repository。
- 黄金夹具隔离铁律不变：仅限 `backend/tests/v2_golden/` 与 `data/v2_golden/`，严禁混入生产 `doris` 兜底逻辑。

---

## 11. 本文件对应的提交

- 分支/远端：`repo222/main`（不推 `origin`，不使用 `--no-verify`）
- 历史提交：`fcd9157 feat(p0): add P0-3 golden dataset spec, fixtures, truth workbook and review guide`
- P0-3-Final 收口提交：仅追加 P0-3-Final 四件事及对应文档/截图，提交范围 `docs/v2_p0/**`、`backend/tests/v2_golden/**`、`data/v2_golden/SCM_v2_Golden_Dataset.xlsx`（具体 hash 见 `git log -1`）
