# P0-3-Final 自审与对抗评审报告

| 项目 | 内容 |
| :--- | :--- |
| 阶段 | P0-3-Final（路径去中文 / ADR-04 默认 SOFT 规则 / GS 断言与一键校验 / VRT） |
| 基线 | `repo222/main` @ `fcd9157` |
| 规格版本 | `P0-3-SPEC-001@v1.0.2` |
| 结论 | **PASS（537 项校验、exit 0；Reviewer 复核通过）**，等待用户审核，通过后启动 P1-1 |
| 执行环境说明 | 原工作机 `DESKTOP-F5TA3OC` 本轮离线，改在在线设备 `SK-20250514BTPG` 的干净克隆 `E:\p0_3_final_repo`（同一 `repo222/main`）执行并推送；原机器恢复后执行 `cd /d E:\new && git pull repo222 main` 同步 |

## 1. 分工与文件所有权（无越权、无重叠）

| 角色 | 本轮改动文件 | 核对 |
| :--- | :--- | :--- |
| Lead | `docs/v2_p0/P0_3_Review_Guide.md`、`docs/v2_p0/P0_3_Golden_Dataset_Spec.md`、`docs/v2_p0/reviews/P0_3_Gate_Report.md`、`docs/v2_p0/reviews/P0_3_Reviewer_Report.md`、`docs/v2_p0/reviews/P0_3_Final_Report.md`；`git mv` 工作簿路径 | 只动文档与路径迁移；未改 DDL/业务代码 |
| Worker-A | `backend/tests/v2_golden/fixtures/pg_ai_experience_rules.json`、`manifest.json`、`fixtures/README.md` | 只动基线夹具与说明；规则仍严格为 PG DDL 18 列 |
| Worker-B | `backend/tests/v2_golden/fixtures/gs/*`（6 文件）、`backend/tests/v2_golden/expected/GS-01..07.json`（7 文件）、`backend/tests/v2_golden/verify_golden_kit.py`；`data/v2_golden/SCM_v2_Golden_Dataset.xlsx` 列宽/S00 版本号修复 | 只动断言、校验器与工作簿版式；未新增 9 方案公式 Sheet |
| Reviewer | 独立重读最终文件、复跑校验器、逐张检查 4 张 VRT PNG；提出 V-01/V-02/V-03 并复核修复结果 | 未替 Worker 盖章；未改动工作区文件 |

**未触碰红线**：`infra/**` DDL、`backend/app/**` 业务代码、7 个历史演示种子脚本、`origin` 远端均无改动；未使用 `--no-verify`；黄金夹具仅位于 `backend/tests/v2_golden/` 与 `data/v2_golden/`。

## 2. 四项收口变动清单

1. **路径去中文**：工作簿由中文目录 `git mv` 至 `data/v2_golden/SCM_v2_Golden_Dataset.xlsx`，同步更新 5 份文档/说明中共 14 处引用；仓库内已无旧中文路径引用。
2. **ADR-04 软约束对齐**（`pg_ai_experience_rules.json`，2 行，manifest 已重算）：
   - 保留 `EXP-GS06-R01`：`constraint_strength=HARD`、`priority_weight=90`、`status=DRAFT`、`conflict_check_status=PASSED`、`source_exception_id=EV-GS04-001`；`title_zh` 改为 `A客户订单永不顺延（人工显式升格 HARD 特例）`，`conflict_detail_json={"manual_escalation":true,"note":"人工显式升格 HARD 特例；默认规则强度为 SOFT"}`。
   - 新增 `EXP-DEFAULT-SOFT-01`：`constraint_strength=SOFT`、`priority_weight=40`（1–100 内）、`status=ACTIVE`、`scope_json={"factory_code":"FAC01"}`、`compiled_dsl_json={"type":"PREFER_CONSECUTIVE_SAME_CATEGORY","group_by":"category_code","soft_penalty_weight":40,"allow_violation":true}`、`conflict_check_status=PASSED`、`conflict_detail_json={"checked_against":["EXP-GS06-R01"],"result":"NO_CONFLICT",...}`。
   - `pg_ai_experience_rules.json` 新 sha256：`acd89c037cf8a4027d223e2158ece1db7e5d8ca31134a1e13e1ef2fc056cded1`（2026 bytes，2 行）；`manifest.json` 同步升为 `P0-3-SPEC-001@v1.0.2`。
3. **最小可执行断言与校验器**：
   - `fixtures/gs/`：`GS-03_exception_event.csv` + `GS-03_overlay.json`（`EV-GS03-001` RUSH_ORDER 120 箱 + 追加 `SO-2611`）、`GS-04_exception_event.csv` + `GS-04_overlay.json`（`EV-GS04-001` LINE_OUTAGE；LN-02 01-07/01-08 `net=0`、加班上限 0、`downtime_deduct=effective=6.4`）、`GS-05_exception_event.csv` + `GS-05_overlay.json`（`EV-GS05-001` RM_QC_REJECT；`B-RM01-2606`→REJECTED；RM-01 可用 2000/冻结 600/总库存 2600；2 张阻塞工单 171.52kg）。
   - `expected/GS-01..07.json`：7 大场景精简机器断言（含 GS-01/02/03/04/05 精确 KPI、GS-06 规则闭环字段与 hit_count 0→1、GS-07 v1=0.9000 / v2=0.8750 / delta=-0.0250 / 逐物料值）；GS-05 固化 `LN-01→LN-02` 分配顺序假设（RR-16）。
   - `backend/tests/v2_golden/verify_golden_kit.py`：一键校验 DDL 表头/顺序、PK/FK、DWS 库存分桶与在途 7 天、42 行产能公式、manifest 字节/sha256/行数、两条经验规则、GS 覆盖层、7 份 expected（含 GS-07 从 30 天发运独立重算）、Excel 15 Sheet/2370 公式/0 错误值/缓存值/S90 与 9 方案 KPI 对账。
4. **VRT（改动必截前后对比）**：Excel COM 导出 PDF → PyMuPDF 200 DPI PNG，产物在 `docs/v2_p0/vrt/`：
   - `S09_KPI_before.png`（`937d71611538dd59…`）→ `S09_KPI_after.png`（`cb3156a22b74c524…`）：**修复前** A23「利润变动（profit_amount_nullable）」右括号被列宽截断；**修复后** A 列宽 30→38，标签完整显示，无截断/错位。
   - `S90_Checks_before.png`（`0734f95de18efc26…`）→ `S90_Checks_after.png`（`ddf470ce8c3f93b8…`）：**修复前** 表头 D/E/F/G/I/J/K/L 列出现词中换行（如 `inventory_do s total`、`changeover_cou nt`）；**修复后** 加宽 D–M 列，表头单行完整显示，`S90_Checks!B30=PASS`、10/10 方案 `OK`、无 `#REF!/#VALUE!/#NAME?` 等错误值，无重叠/错位。
   - 工作簿同步将 `S00_README!B4` 规格版本更新为 `v1.0.2`；Excel `CalculateFull` 重算保存，复核公式数仍为 2370、全部缓存值复核通过。**因仅改列宽/说明文字，S09_KPI 与 S90_Checks 的数据值零变化；新增 SOFT 规则只作用于 PG JSON 夹具，不改变工作簿基线真值。**

## 3. 契约核对结果

| 核对项 | 结果 |
| :--- | :--- |
| 9 张 Doris CSV 表头 vs `doris_v2_init_ddl.sql` | 100% 一致（按列名与顺序）；`fixtures/gs/` 3 张事件 CSV 表头与 `dwd_scm_exception_event` DDL 一致 |
| 3 个 PG JSON 字段 vs `pg_v2_control_plane_ddl.sql` | 全部行 keys/顺序与 DDL 列完全一致（经验规则 18 列、控制面 12 列、业务字典 14 列）；经验规则 2 行 |
| 默认 SOFT 规则 & HARD 特例 | `EXP-DEFAULT-SOFT-01` 为 SOFT/ACTIVE/weight 40/PASSED/NO_CONFLICT；`EXP-GS06-R01` 为 HARD/90/DRAFT 且标题与 conflict_detail 均标注人工显式升格特例 |
| manifest | 12 个基线数据文件行数/字节/sha256 全部匹配；全部 LF 无 CRLF |
| DWS / 产能 / 在途 | DWS 四桶与 DWD 批次重算一致（含近效期 40 箱分类）；在途 7 天口径一致；42 行产能公式全部成立 |
| expected | 7 个场景齐全，断言数均 ≥3、ID 唯一；GS-03/04/05 覆盖层路径存在；GS-07 独立重算与 expected 数值一致 |
| Excel 真值表 | 15 Sheet、2370 公式、0 公式错误值；`S90_Checks!B30=PASS`、`B5:B14` 10/10 OK、`D18:D29` 全 OK、S20/S21/S22 断言汇总全 OK |
| 模拟数据隔离 | 无生产代码改动，无 DDL 改动，无 7 个历史种子脚本改动 |

## 4. 实跑命令与原始输出

命令：`python backend\tests\v2_golden\verify_golden_kit.py`

```text
[1/6] 基线文件 / DDL 表头 / manifest 哈希
[2/6] 引用完整性 / DWS 聚合 / 产能公式
[3/6] PG 控制面 / 经验规则 / 业务字典
[4/6] GS-03/04/05 事件覆盖层
[5/6] expected/GS-01..07 断言与 fixture 交叉核对
[6/6] Excel 真值表（data/v2_golden）缓存值/公式/方案 KPI 对账
------------------------------------------------------------
VERIFY_GOLDEN_KIT: PASS (checks=537, errors=0)
```

退出码：`EXIT=0`（原始输出已捕获为 `E:\p0_3_final_vrt_tmp\verify_output.txt`）。

VRT 渲染命令链：Excel COM 打开工作簿 → 分别导出 `S09_KPI` / `S90_Checks` 为单页 PDF（横向、适应一页）→ PyMuPDF 200 DPI 输出 PNG；前后 4 张截图尺寸均为 `2339×1654`。

## 5. 独立对抗评审发现与遗留风险

**已关闭问题**
- **V-01（Reviewer，高）**：初始 VRT 截图发现 `S09_KPI!A23` 标签右边框截断「）」。已加宽 A 列并重渲染；修复后截图逐张复核无截断。
- **V-02（Reviewer，中）**：`S90_Checks` 表头多列词中换行，影响可读性。已加宽 D–M 列；修复后表头单行显示、数据未变。
- **V-03（Reviewer，高）**：`verify_golden_kit.py` 初版 DWS 可用库存重算未剔除近效期批次（`FG-MTS-01` M01-B 40 箱），导致 1 项 FAIL。已按 `remaining_days×3 < shelf_life_days` 修正为 total/usable/qc_blocked/near_expiry 四桶重算，复跑 537 项全 PASS。

**遗留风险/待确认（不影响本轮通过）**
- **RR-21**：`S90_Checks` 加宽后仍按 A4 一页缩放，200 DPI 截图中字号较之前略小（内容完整可读，屏幕查看不受影响）；如要求更大字号可改横向分页/多页导出。
- **RR-22**：`expected/GS-01..07.json` 的 `metric` 是给 P1 求解器的机器断言契约标签；本轮校验器只验证夹具/工作簿/预期值一致性，P1 需把标签映射到实际引擎输出并逐条断言。
- **RR-23**：`EXP-GS06-R01` 基线仍为 `DRAFT`，重跑前需由 GS-06 流程确认置 `ACTIVE` 并完成 hit_count 0→1；`EXP-DEFAULT-SOFT-01` 是默认 SOFT 样本，P1 严禁把默认经验规则写成 HARD。
- **RR-17**：GS-03 方案 B 顺延 A 类客户 SO-2610 仍符合规格 §9.1 的「B 仅 KA 必须按期」假设；若业务要求 B 不得延期 A 类，需回 S1 改约束并重算。
- **RR-19**：工作簿缓存值依赖 Excel 重算保存；`verify_golden_kit.py` 已对缓存值、2370 公式与 S90 结论做复核。

## 6. 推送 `repo222 main` 命令（Windows cmd.exe 单行）

```bat
cd /d E:\p0_3_final_repo && git push repo222 main
```

> 已执行提交并推送 `repo222/main`（仅 `repo222`，未推 `origin`，未用 `--no-verify`）。原工作机同步：`cd /d E:\new && git pull repo222 main`。
