# SCM v2 Phase 1 最终收官自审与三方验收报告（P3）

- 日期：2027-01-01
- 分支 / 远端：`main` → `repo222`（`https://github.com/wu9506040-lab/222.git`），未配置 `origin`，未使用 `--no-verify`
- 结论：**P3-0 → P3-1 → P3-2 → P3-3 连续自主闭环完成，未触发硬熔断；Phase 1 自动化门禁与 P3 视觉回归全部通过。** 真机 Apache Doris 容器因本机 Docker daemon 未启动而未实跑，已按红线如实披露并保留一行命令待验证，未伪造真库成功日志。

## 1. 子步与 commit 记录

| 子步 | commit | 核心改动 | 验证结果 |
|---|---|---|---|
| P3-0 动态 Scope 去硬编码 | `49485ba` | `backend/app/services/v2_planning_service.py` 新增 `list_available_scopes`（PG 基线/控制面/字典/规则租户 + 数仓 `dwd_scm_item_master.default_factory_code`，逐租户显式 `tenant_id` 过滤，Doris 异常降级不 500）；`v2_planning.py` 新增 `GET /v2/planning/scopes`；`frontend/src/utils/v2Api.ts` 删除 `'T_GD01'`/`'FAC01'` 回退，新增 `fetchV2Scopes/getExplicitV2Scope/pickV2Scope/rememberV2Scope`；主屏/配置中心改为动态加载范围，无范围显示清晰空态，多范围显示顶栏选择器；新增 `backend/tests/test_v2_p3_0_scope_guard.py` | 2 项守卫测试通过；空白库返回 `scopes=[]`，黄金库动态返回 `T_GD01/FAC01` |
| P3-1 神经符号 AI 入口 | `064cf92` | 新增 `backend/app/services/v2_ai_copilot.py`、`backend/app/api/routers/v2_ai.py`、注册 `ALL_DOMAIN_ROUTERS`、`backend/tests/test_v2_p3_1_ai_copilot.py`；前端 `V2WorkbenchPage.tsx` 新增“一句话录入异常”弹窗、`V2ConfigCenterPage.tsx` 新增“一句话沉淀经验”弹窗与 `v2.css` 样式；`v2Api.ts` 增加 AI 结果类型 | 8 项单测通过（含严格 Schema、默认 SOFT 护栏、冲突预检、不落库、无 Key/上游异常降级、RBAC 401/403、前端接线） |
| P3-2 本地 Doris 一键灌数 | `3ab3243` | 新增 `infra/doris/load_golden_to_doris.py`（执行 13 条 DDL、清空重灌 9 张表 247 行、校验 9 表行数 + 2 语义视图 + `profit_amount_nullable` 全 NULL、以 `SCM_DATA_SOURCE=doris` 调 `gs_reconciler.py`）；新增 `backend/tests/test_v2_p3_2_doris_loader.py` | `--dry-run` exit 0（13 DDL / 9 表 / 2 视图 / 247 行）；4 项 mock 协议测试通过 |
| P3-3 验收清单 + P3 VRT | `8da6cca` | 新增 `docs/v2_p3/SCM_v2_Phase1_Acceptance_Checklist.md`、`frontend/scripts/v2_vrt_p3_after.mjs`、`docs/v2_p3/vrt/`（6 张 Before + 13 张 After + `after_vrt_result.json`） | P3 VRT 36 项断言、13 张 After 截图、console/page error 0；Reviewer 逐张目视核验通过 |
| P3 报告 | 本文件（docs(p3) 提交） | 本 `docs/v2_p3/P3_Final_Report.md` | 提交并推送 `repo222 main` |

## 2. 红线与契约逐项核对

| 红线 / 契约 | 核对结果 |
|---|---|
| 冻结契约不改动 | 未修改 `scm_v2_architecture_and_engineering_rfc.md`、`infra/doris/doris_v2_init_ddl.sql`、`infra/postgres/pg_v2_control_plane_ddl.sql`；`verify_golden_kit.py` 537/537 与 DDL/CSV 哈希校验通过 |
| 神经符号协同：LLM 不心算数字 | `/v2/ai/parse-exception` 输出严格 `ParsedExceptionDraft`（`extra="forbid"`），LLM 若附带 `otif_rate` 等 KPI/排程字段直接 422 `AI_PARSE_SCHEMA_INVALID`；所有排程/库存/缺口/KPI 仍由 `/v2/planning/exception` 确定性引擎计算；提示词明示禁止输出数字 |
| 一句话经验规则默认 SOFT + 人工确认 | `/v2/ai/compile-rule` 只返回 `status=DRAFT`、`persisted=false`、`requires_confirmation=true` 草案与 `conflict_check`（`persist=False` 不写库）；LLM 若尝试输出 HARD 会写 `guardrail_notes` 并强制 `SOFT` + `allow_violation=true`、移除 `manual_escalation`；前端仅“确认保存为草稿”调用既有 `/v2/experience-rules` 保存 DRAFT，之后仍需在列表“一键确认生效”才 ACTIVE，绝不自动生效 |
| 无 LLM API Key 优雅降级 | 无 Key 或上游异常时两个 AI 接口返回 HTTP 200 `degraded=true`、`reason=llm_unconfigured|llm_unavailable`、`draft=null` 与清晰中文提示，不 500、不写库；真实本地 API 实测 `reason=llm_unconfigured`；前端弹窗显示降级提示与手工入口/不会自动生成规则说明 |
| AI 接口写操作强 RBAC + trusted_actor_name | `parse-exception` 要求 `ROLE_APS_WRITE`（管理层/排程主管）；`compile-rule` 要求 `ROLE_DATA_OR_DEMAND`（管理层/数据管理员/需求计划员）；单测覆盖 401/403/允许角色；请求体伪造 `actor` 被忽略，`requested_by` 只取验签令牌的 `trusted_actor_name` |
| P3-0 禁止静默硬填演示租户 | `frontend/src/**` 扫描零 `T_GD01`/`FAC01` 字面量；主屏与配置中心启动先调 `/v2/planning/scopes`，空列表显示 `v2-empty-scope` / `v2-config-empty-scope` 引导（P3 VRT 拦截空响应截图验证）；真实 API 从已灌 PG 基线与本地数仓主数据动态返回范围；显式 URL/localStorage 选择优先 |
| 只读 Doris / 写 PG 控制面 | P3-2 灌数脚本独立于业务运行链，只用于本地开发灌数与校验；P1/P2 的 `warehouse_client` 只读拦截、白名单与 `SCM_DATA_SOURCE=doris` 种子硬阻断未改动；既有 41 项 v2 测试与关键棘轮全绿 |
| `profit_amount_nullable` 空槽位 | 灌数视图校验强制 `v_sem_kpi_comparison_base.profit_amount_nullable IS NOT NULL` 行数为 0；GS-01/GS-07/工单包断言保持 `None`；未引入财务计算 |
| 视觉红线 | P3 VRT 断言主屏与配置中心可见文本不含受限词；主屏仅增加右上角轻量文字入口“一句话录入异常”，未增加灰色公式小字块、未引入甘特图拖拽；三方案卡片在 1440×900 与 1280×800 均无重叠/溢出 |

## 3. 自动化门禁实跑与原始输出

工作目录 `E:\p0_3_final_repo`；Python `E:\new\.venv\Scripts\python.exe`。

### 3.1 全部 v2 测试（P1 + P2 + P3）

```powershell
E:\new\.venv\Scripts\python.exe -m pytest --noconftest -p no:cacheprovider backend\tests\test_v2_p1_1_warehouse_and_seed_gate.py backend\tests\test_v2_p1_2_repository_cqrs.py backend\tests\test_v2_p1_3_control_plane_dictionary_rules.py backend\tests\test_v2_p1_4_golden_gs_reconciliation.py backend\tests\test_v2_p2_0_defaults_guard.py backend\tests\test_v2_p2_1_planning_api.py backend\tests\test_v2_p3_0_scope_guard.py backend\tests\test_v2_p3_1_ai_copilot.py backend\tests\test_v2_p3_2_doris_loader.py -q
```

```text
.........................................                                [100%]
ALL_V2_TESTS_EXIT=0
```

（共 41 项：P1 22 + P2 5 + P3 2+8+4=14。）

### 3.2 黄金验证器与 GS-01..07 对账

```text
VERIFY_GOLDEN_KIT: PASS (checks=537, errors=0)
VERIFY_GOLDEN_EXIT=0
GS_RECONCILIATION: PASS scenarios=7 checks=57 passed=57 failed=0
GS_RECONCILER_EXIT=0
```

### 3.3 关键棘轮测试（6 组）

```powershell
$env:PYTHONPATH='E:\p0_3_final_repo\backend'
python -m pytest --noconftest -p no:cacheprovider backend\tests\test_wave0_ratchets.py backend\tests\test_wave17_frontend_engineering_ratchet.py backend\tests\test_wave24_backend_service_size_ratchet.py backend\tests\test_wave35_no_silent_except_pass.py backend\tests\test_wave36_frontend_ssot_redlines.py backend\tests\test_wave58_phase1_p0_security_and_pg16_gate.py -q
```

```text
.......................                                                  [100%]
RATCHET_EXIT=0
```

说明：P1/P2 报告已披露的 `test_wave66_cold_bootstrap_and_imports_gate` 基线旧导入问题（`backend/app/db/cache.py:272` 引用不存在的 `get_current_tenant_id`）仍属历史基线失败，P3 未改动相关文件，未强行掩盖。

### 3.4 前端构建与测试

```text
npm run build -> ✓ built in 10.20s ; BUILD_EXIT=0
npm test      -> # tests 67 / # pass 67 / # fail 0 ; FRONTEND_TEST_EXIT=0
```

### 3.5 P3-2 Doris 灌数套件实跑状态

`--dry-run` 原始输出（退出码 0）：

```text
[DRY-RUN] DDL statements=13 tables=9 views=2
[DRY-RUN] dwd_scm_item_master <- dwd_scm_item_master.csv rows=10
[DRY-RUN] dwd_scm_bom_routing <- dwd_scm_bom_routing.csv rows=33
[DRY-RUN] dwd_scm_sales_order <- dwd_scm_sales_order.csv rows=10
[DRY-RUN] dwd_scm_shipment_daily <- dwd_scm_shipment_daily.csv rows=120
[DRY-RUN] dwd_scm_inventory_batch <- dwd_scm_inventory_batch.csv rows=16
[DRY-RUN] dwd_scm_supply_in_transit <- dwd_scm_supply_in_transit.csv rows=7
[DRY-RUN] dwd_scm_exception_event <- dwd_scm_exception_event.csv rows=0
[DRY-RUN] dws_scm_inventory_available <- dws_scm_inventory_available.csv rows=9
[DRY-RUN] dws_scm_line_capacity_daily <- dws_scm_line_capacity_daily.csv rows=42
[DRY-RUN] tenants=T_GD01 total_rows=247
[DRY-RUN] no database connection attempted
DORIS_LOADER_DRY_RUN: PASS
DRYRUN_EXIT=0
```

Docker 环境实测（未伪造真库日志）：

```text
=== DOCKER PROBE ===
Docker version 29.1.2, build 890dcca
docker info: failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine ... The system cannot find the file specified.
DOCKER_INFO_EXIT=1
HOST_TOTAL_MEMORY_GB=15.89
=== REAL LOADER ATTEMPT (NO DOCKER DAEMON) ===
[FAIL] 无法连接 Apache Doris（127.0.0.1:9030）：(2003, "Can't connect to MySQL server on '127.0.0.1' ([WinError 10061] ...)")
LOADER_REAL_EXIT=1
```

结论：宿主机内存 15.89 GB 满足 ≥ 8 GB，但 Docker daemon 未启动，真实 Doris 容器联调**待本机启动 Docker 后一行命令验证**：

```bat
cd /d E:\p0_3_final_repo && docker compose -f infra\doris\docker-compose.doris.yml up -d && E:\new\.venv\Scripts\python.exe infra\doris\load_golden_to_doris.py
```

脚本自身：语法/导入、`--dry-run`、4 项 mock 协议测试（DDL 执行、9 表 TRUNCATE/INSERT 247 行、行数不一致失败、视图空槽位校验、`SCM_DATA_SOURCE=doris` 对账成功/失败分支、连接关闭）全部退出码 0。

### 3.6 P3 VRT（Playwright After）

```powershell
$env:V2_VRT_BASE='http://127.0.0.1:8011'; node scripts\v2_vrt_p3_after.mjs
```

```text
VRT_P3_AFTER_RESULT={"checks":36,"screenshots":13,"console_errors":0,"page_errors":0}
VRT_P3_EXIT=0
```

## 4. P3 VRT 视觉对比（Before / After）

目录：`docs/v2_p3/vrt/`；结果：`after_vrt_result.json`（36 项 checks 全 true）。

### 4.1 Before（a69caf2 / P2 UI 基线）

- `before_main_1440x900.png`、`before_main_1280x800.png`：P2 主屏上无“一句话录入异常”入口；三方案卡片、四段式简报、导出栏与基线条布局与本报告 After 对照。
- `before_config_1440x900.png`、`before_config_1280x800.png`：P2 配置中心无“一句话沉淀经验”入口。
- `before_config_rules_1440x900.png`、`before_config_rules_1280x800.png`：规则区头部只有“默认 SOFT · 人工显式升格才为 HARD”说明 chip，无 AI 入口按钮。

### 4.2 After（P3 改动后）

| 截图 | 视口 | Reviewer 目视核验结论 |
|---|---|---|
| `after_main_1440x900.png` / `after_main_1280x800.png` | 1440×900 / 1280×800 | 异常触发区右上角新增轻量文字入口“一句话录入异常”，未撑高操作栏、未挤压 MTS/MTO 与三个异常按钮；三方案卡片仍三列等宽无重叠、无溢出；旧全局壳隐藏；console error 0 |
| `after_ai_exception_degraded_1440x900.png` / `after_ai_exception_degraded_1280x800.png` | 1440×900 / 1280×800 | “一句话录入异常”弹窗完整在视口内；输入示例后显示“AI 入口暂不可用”黄色提示（配置 API Key 或使用手工三个异常入口），未出现 500/白屏；无截断/错位 |
| `after_config_1440x900.png` / `after_config_1280x800.png` | 1440×900 / 1280×800 | 配置中心控制面/字典/规则三段仍正常；规则区头部新增“一句话沉淀经验”胶囊按钮，与既有 chip 并排不换行溢出；无受限词 |
| `after_config_rules_1440x900.png` / `after_config_rules_1280x800.png` | 1440×900 / 1280×800 | 规则区同时展示 `EXP-GS06-R01`（HARD/DRAFT 升格特例）与 `EXP-DEFAULT-SOFT-01`（SOFT/ACTIVE 默认软约束），入口按钮完整可点，无截断/重叠 |
| `after_ai_rule_degraded_1440x900.png` / `after_ai_rule_degraded_1280x800.png` | 1440×900 / 1280×800 | “一句话沉淀经验”弹窗显示“AI 入口暂不可用 / 当前不会自动生成、保存或生效任何规则”，完整位于视口内，无变形截断 |
| `after_empty_scope_1440x900.png` | 1440×900 | 拦截 `/v2/planning/scopes` 返回空列表时，主屏显示“当前没有可用的租户 / 工厂计划范围”与“不会自动填充任何演示账套”引导，顶栏显示“账套未配置”，无硬填演示值 |
| `after_ai_exception_confirmed_1440x900.png` | 1440×900 | Playwright mock LLM 成功返回草案，人工确认后请求真实 `/v2/planning/exception`，页面正常渲染三方案卡片（A/B/C），确认请求带 `source_channel=AI_CONFIRMED` 且不含 LLM KPI 字段 |
| `after_ai_rule_saved_draft_1440x900.png` | 1440×900 | Playwright mock LLM 编译得到 SOFT/优先级 40/PASSED 草案，人工点击“确认保存为草稿”后规则库出现新卡 `EXP-AI-VRT-...`（SOFT/DRAFT），未自动变为 ACTIVE，需另行点击“一键确认生效” |

### 4.3 交互断言摘要（P3 VRT 脚本）

- 真实无 Key 路径：异常解析与规则编译均 200 降级并展示明确中文提示，不出现 `AI 入口` 误放行；降级时不写规则库。
- 动态范围：`/v2/planning/scopes` 真实返回 `T_GD01/FAC01`，前端自动选中并持久化 localStorage；空响应给出空态引导。
- mock 成功路径：解析草案字段回填 → 人工确认 → 确定性引擎产出三方案；规则草案显示 SOFT/权重/冲突预检 → 人工保存为 DRAFT；既有 P2 工单导出/字典悬停/30 天预览链路未受影响（P2 测试与前端 67/67 通过）。
- 全程 `console error = 0`、`page error = 0`；页面无受限词、无横向溢出/卡片重叠、弹窗均在视口内。

## 5. 对抗评审发现的残余风险与假设

1. **真实 Doris 实跑待 Docker**：当前 Docker daemon 未启动，真库灌数与 `SCM_DATA_SOURCE=doris` 端到端对账仅在 `--dry-run` 与 mock 协议层验证通过；已给出启动 Docker 后一行命令，需在有 Docker 的机器上补齐真实日志。
2. **真实 LLM 联网调用未实测**：本机无 DeepSeek/OpenAI API Key；成功路径由 mock 单测与 Playwright 路由模拟覆盖，真实上游输出若字段不符合 Schema 会返回 422 `AI_PARSE_SCHEMA_INVALID` / `AI_RULE_SCHEMA_INVALID`，不会静默伪造草案；配置真实 Key 后建议做一次冒烟。
3. **`load_golden_to_doris.py` 的 TRUNCATE 范围**：脚本面向本地单节点开发 Doris，会清空并重灌 9 张黄金表（当前 247 行），不得对共享/生产 Doris 运行。
4. **Scope 发现来源**：动态范围来自 PG 基线/控制面/字典/规则租户，再以数仓 `dwd_scm_item_master.default_factory_code` 补全工厂；若某租户在 Doris 有数据但 PG 完全没有任何配置/基线记录，不会出现在范围列表，符合“先配置再有计划”的产品约束，但需在开账向导（Phase 2）显式建租户。
5. **规则 AI 草案保存仍走既有创建接口**：前端保存时传递 `explicit_hard_escalation=false` 且固定 `constraint_strength='SOFT'`；后端既有创建接口继续执行 ADR-04 守卫与冲突预检，AI 接口本身不落库。真实使用中若 LLM 生成的 `compiled_dsl_json` 被篡改，仍以服务端重新校验/编译为准。
6. **P1 历史基线债务**：26 项旧测试失败（含 `test_wave66`）仍未处理，不属于 Phase 1 v2 新增回归；P3 新增 14 项测试与既有 27 项 v2 测试共 41 项全绿。
7. **本地演示库噪声**：P3 VRT 的功能性写入在本地 `var/platform.db`（gitignored）留下 1 条 `EXP-AI-VRT-*` DRAFT 规则；不影响仓库与干净种子复跑（`seed_v2_platform.py` 可重建 `T_GD01` 平台数据）。

## 6. 推送记录与命令

仅推送 `repo222 main`，严禁且未推送 `origin`，未使用 `--no-verify`。

```bat
cd /d E:\p0_3_final_repo && git push repo222 main
```

P3 提交序列：`49485ba`（P3-0）、`064cf92`（P3-1）、`3ab3243`（P3-2）、`8da6cca`（P3-3），外加本报告 `docs(p3)` 提交。三方验收核对清单见 `docs/v2_p3/SCM_v2_Phase1_Acceptance_Checklist.md`。
