# SCM v2 Phase 1 三方验收核对清单（Acceptance Checklist）

- 文档版本：Phase 1 收官（P3-3）
- 适用基线：`main` 分支 `repo222`（P3-3 前最新代码提交 `3ab3243`；P3 报告提交见 `git log -1`）
- 验收范围：**1 工厂 × 2 周黄金数据集（GS-01–GS-07）**、Doris 只读事实层 + PG 控制面双存储、MTS/MTO 快切、3 类异常 → A/B/C 三方案 + 四段式白话简报、标准可执行工单包、版本化控制面/业务数据字典 30 天影响预览/AI 经验规则默认 SOFT 闭环、神经符号 AI 入口（一句话异常解析 + 一句话经验规则编译）、本地 Doris 一键灌数套件。

## 1. 本地一键启动命令

所有命令默认工作目录为仓库根目录（本机为 `E:\p0_3_final_repo`，其他机器替换为实际克隆路径）。

### 1.1 前置：构建前端（首次或前端改动后）

```bat
cd /d E:\p0_3_final_repo\frontend && npm install --no-audit --no-fund && npm run build
```

说明：`npm run build` 已包含 `tsc --noEmit` 类型检查与 Vite 生产构建；后端 FastAPI 直接托管 `frontend/dist`。

### 1.2 `local` 演示模式（黄金夹具本地离线，不依赖 Docker/Doris）

```bat
cd /d E:\p0_3_final_repo
set SCM_DATA_SOURCE=local
E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\seed_v2_platform.py var\platform.db
E:\new\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

- 登录：`admin / 123456`。
- 主工作台：`http://127.0.0.1:8000/v2`；配置中心：`http://127.0.0.1:8000/v2/config`。
- 说明：`seed_v2_platform.py` 仅用于本地黄金数据集演示/VRT，位于测试目录内，不接入生产启动链；`SCM_DATA_SOURCE=doris` 会硬阻断历史演示种子，`local` 模式演示种子仍需显式 `SCM_ALLOW_DEMO_SEED=true`，不会静默灌入。
- 无大模型 API Key 时：主屏“一句话录入异常”与配置中心“一句话沉淀经验”会显示优雅降级提示，手工三个异常入口与全部确定性功能不受影响。

### 1.3 `doris` 真库模式（Apache Doris 2.1+ 单节点 1 FE + 1 BE）

前置：Docker 引擎可用且宿主机分配给 Docker 的内存 ≥ 8 GB；Windows WSL2 需先执行 `wsl -d docker-desktop -u root sysctl -w vm.max_map_count=2000000`。

```bat
cd /d E:\p0_3_final_repo
docker compose -f infra\doris\docker-compose.doris.yml up -d
mysql -h 127.0.0.1 -P 9030 -u root -e "ALTER SYSTEM ADD BACKEND 'doris-be:9050';"
E:\new\.venv\Scripts\python.exe infra\doris\load_golden_to_doris.py --dry-run
E:\new\.venv\Scripts\python.exe infra\doris\load_golden_to_doris.py
```

`load_golden_to_doris.py` 会自动完成：执行 `infra/doris/doris_v2_init_ddl.sql`（9 张表 + 2 个语义视图）→ 将 `backend/tests/v2_golden/fixtures/*.csv` 灌入 `scm_dw`（9 张表共 247 行）→ 校验 9 张表行数与 2 个语义视图（`v_sem_net_requirement_input`、`v_sem_kpi_comparison_base`）→ 以 `SCM_DATA_SOURCE=doris` 调用 `gs_reconciler.py` 跑 GS-01..GS-07 对账。

随后启动真库模式后端（PG 控制面仍使用本地平台库，需先灌控制面/字典/规则/基线工单）：

```bat
set SCM_DATA_SOURCE=doris
set DORIS_HOST=127.0.0.1
set DORIS_PORT=9030
set DORIS_USER=root
set DORIS_PASSWORD=
set DORIS_DATABASE=scm_dw
E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\seed_v2_platform.py var\platform.db
E:\new\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

只跑 doris 模式对账：

```bat
set SCM_DATA_SOURCE=doris && E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\gs_reconciler.py
```

> 本机当前状态：Docker CLI `29.1.2` 存在、宿主机总内存 `15.89 GB`（≥ 8 GB），但 Docker daemon 未启动（`npipe:////./pipe/dockerDesktopLinuxEngine` 不存在），因此**尚未完成真 Doris 容器实跑**；`--dry-run` 已通过（13 条 DDL、9 张表、2 个视图、247 行），mock 协议测试 4/4 通过。待本机启动 Docker Desktop 后执行上面一行 `load_golden_to_doris.py` 即可完成真库端到端验证，不伪造任何真库成功日志。

### 1.4 大模型 AI 入口配置（可选）

- 复用仓库现有 `llm_client.chat_json`（DeepSeek / OpenAI 兼容 / Ollama / 火山方舟）。
- 环境变量：`LLM_API_KEY`、`LLM_BASE_URL`（DeepSeek 为 `https://api.deepseek.com/v1`）、`LLM_MODEL`（如 `deepseek-chat`）；也可在平台模型配置中保存。
- 未配置 Key 或上游不可用时：`/api/v1/v2/ai/parse-exception` 与 `/api/v1/v2/ai/compile-rule` 返回 `degraded: true` 与清晰提示（HTTP 200，不 500 崩溃），不生成任何伪造草案、不写库、不自动生效。

## 2. 本地一键门禁命令（Phase 1 全套）

```bat
cd /d E:\p0_3_final_repo
E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\verify_golden_kit.py
E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\gs_reconciler.py
E:\new\.venv\Scripts\python.exe -m pytest --noconftest -p no:cacheprovider backend\tests\test_v2_p1_1_warehouse_and_seed_gate.py backend\tests\test_v2_p1_2_repository_cqrs.py backend\tests\test_v2_p1_3_control_plane_dictionary_rules.py backend\tests\test_v2_p1_4_golden_gs_reconciliation.py backend\tests\test_v2_p2_0_defaults_guard.py backend\tests\test_v2_p2_1_planning_api.py backend\tests\test_v2_p3_0_scope_guard.py backend\tests\test_v2_p3_1_ai_copilot.py backend\tests\test_v2_p3_2_doris_loader.py -q
```

- 黄金套件：`VERIFY_GOLDEN_KIT: PASS (checks=537, errors=0)`。
- 对账器：`GS_RECONCILIATION: PASS scenarios=7 checks=57 passed=57 failed=0`。
- 前端：`npm run build`（exit 0）、`npm test`（67/67）。
- Playwright VRT：P3 After 脚本 `frontend/scripts/v2_vrt_p3_after.mjs`（`V2_VRT_BASE=http://127.0.0.1:8011`）覆盖 1440×900 / 1280×800，36 项断言、console/page error 0；P2 脚本 `frontend/scripts/v2_vrt_after.mjs` 保留可复跑。

## 3. 七大黄金场景逐项验收核对表

| 场景 | 验收点（`expected/GS-0x.json` 摘要） | 验证入口 | 验收结果 |
|---|---|---|---|
| GS-01 基线守恒与产能 | MTS 预测基线、可用库存、库存守恒误差 ≤ 0.5、产能违规天数为 0、基线 OTIF=1.0、换型 12 次/530 分、`profit_amount_nullable=null` | `verify_golden_kit.py`、`gs_reconciler.py`、`/v2` 基线条 | PASS（57/57 含此项） |
| GS-02 MTS/MTO 快切 | `FG-MTS-02` 切 MTO 后 `forecast_weight=0`、gross=200、safety=0、planned=120、绑定真实订单行 `SO-2606:45` + `SO-2610:155`、预测驱动工单=0 | `gs_reconciler.py`、`POST /v2/planning/mode-switch`、主屏快切 | PASS |
| GS-03 紧急插单 | 新增 `SO-2611`（FG-MTS-01 / 120 / 2027-01-06）→ A/B/C 三方案、A 方案准时满足、B 方案顺延且换型不增、C 方案平衡；三方案硬约束 OK；简报四段齐全 | 主屏手工异常 / 一句话异常 → `/v2/planning/exception`、`gs_reconciler.py` | PASS |
| GS-04 产线停机缺人 | LN-02 在 2027-01-07~08 停机，停机窗口产出/负荷=0；A/B/C 方案与 C 推荐平衡；规则生效前 B 可顺延 `SO-2610` | 「产线停机缺人」异常入口、`gs_reconciler.py` | PASS |
| GS-05 来料质检不合格 | 批次 `B-RM01-2606` 转 REJECTED 不参与任何方案领料（`rejected_batch_allocs=[0,0,0]`）；列重排前阻塞工单与库存影响；FEFO 排除非 AVAILABLE 批次 | 「来料质检不合格」异常入口、`gs_reconciler.py` | PASS |
| GS-06 AI 经验规则闭环 | `EXP-GS06-R01` 为人工显式升格 HARD 特例；默认规则 `EXP-DEFAULT-SOFT-01` 保持 SOFT；生效后禁止顺延 `CUST-A-02`，相关订单按期、简报答因含规则编码、命中统计递增 | 配置中心冲突预检/一键确认生效、`gs_reconciler.py` | PASS |
| GS-07 业务数据字典 30 天预览 | `otif_rate` v1 生效值 0.9000 → 候选按物料平均 v2 0.8750，delta -0.0250 / -2.50pp；按物料明细；历史快照 0.9000 不变，v2 为 DRAFT | 配置中心编辑公式 → 试算 30 天历史影响弹窗、`gs_reconciler.py` | PASS |
| 补充：工单包与槽位 | 方案 C 标准工单包 `work_order_count=27`、`external_write_performed=false`、`standard_executable=true`、`profit_amount_nullable=null` | 主屏底部一键导出、P2/P3 VRT | PASS |
| 补充：Scope 动态发现 | `/v2/planning/scopes` 从 PG 基线/控制面 + 数仓主数据动态返回 `T_GD01/FAC01`；空白库返回空态，前端不硬填演示租户 | `test_v2_p3_0_scope_guard.py`、P3 VRT | PASS |
| 补充：神经符号 AI | 解析严格 Schema 禁额外 KPI/排程字段；经验规则默认 SOFT、自动冲突预检、不持久化不自动生效；无 Key/上游失败 200 降级；RBAC 401/403 与 trusted actor | `test_v2_p3_1_ai_copilot.py`、P3 VRT | PASS |

## 4. Phase 1 已知边界

1. **范围边界**：Phase 1 以 1 工厂 × 2 周单租户黄金数据集 `T_GD01/FAC01` 为验收真值，支持 3 类异常（紧急插单 / 产线停机缺人 / 来料质检不合格）与 MTS/MTO 快切；不做多工厂跨厂调拨与移动端适配。
2. **不直接写外部系统**：只输出标准可执行工单包 JSON；不调用 ERP/MES/QMS 写接口，`external_write_performed=false`。
3. **财务目标边界**：Phase 1 排程不计算利润/财务结果，`profit_amount_nullable` 恒为 `null` 联邦槽位。
4. **Doris 真实容器联调**：本机 Docker daemon 未启动，真库联调待启动 Docker 后执行 `load_golden_to_doris.py` 验证；已通过 dry-run 与 mock 协议测试，未伪造真库日志。
5. **AI 依赖外部 Key**：无 LLM API Key 时 AI 入口只提供优雅降级提示，手工异常与配置中心功能完全可用；AI 永不计算排程/KPI 数字，规则草案默认 SOFT 且必须人工确认保存，再由人工一键确认生效。
6. **历史测试债务**：仓库 P1 之前基线即有 26 项旧测试失败（P1/P2 报告已逐项披露），不属 Phase 1 v2 代码回归；v2 相关单测、黄金套件与关键棘轮全部绿灯。
7. **前端 Scope 切换**：`/v2/planning/scopes` 返回多个范围时主屏顶栏显示下拉切换器；当前黄金种子仅 1 个范围时不显示多余控件；URL `?tenant=&factory=` 或 localStorage 可显式指定，不提供演示默认值。

## 5. Phase 2 演进接口清单

| 方向 | 当前已冻结/可复用接口 | Phase 2 扩展建议 |
|---|---|---|
| 数仓只读层 | `backend/app/db/warehouse_client.py`（`doris \| local` 双模、SQL 白名单、只读拦截、强制 `tenant_id`） | 增加 Doris 专用批量校验/连接池；保持写入口抛 `WarehouseWriteBlockedError` |
| 语义视图 | `v_sem_net_requirement_input`、`v_sem_kpi_comparison_base`（含 `profit_amount_nullable`） | 接入公司财务宽表点亮 `profit_amount_nullable`；新增视图保稳定契约 |
| Repository CQRS | `backend/app/db/repositories/` 11 个 Repository（只读走 `warehouse_client`，事务写入留 PG） | 多租户扩展时保持 `tenant_id` 强传与新仓储矩阵 |
| 控制面与字典 | `cfg_control_plane_versions`、`cfg_business_dictionary`（版本化、`effective_from`、30 天历史预览） | 接入审批流、灰度发布与批量导入 |
| AI 经验规则 | `ai_experience_rules`（默认 SOFT、冲突预检、确认生效、命中统计）与 `/v2/ai/compile-rule` 草案接口 | 扩展更多 DSL 类型与规则冲突图；保持默认 SOFT/人工确认门禁 |
| 神经符号入口 | `/v2/ai/parse-exception` 严格 Schema 字段抽取 | 接入多语种/文件异常解析时仍只输出字段，不输出排程数字 |
| 计划引擎 | `v2_planning_engine.py`、`v2_planning_service.py`、`/v2/planning/*` | 增加更多异常类型、跨工厂产能与滚动计划 |
| 工单包输出 | 标准可执行工单包 JSON（带 `standard_executable` / `external_write_performed`） | Phase 2 增加 ERP/MES/QMS 适配器时以该包为唯一契约，不绕过只读数仓红线 |
| AI/规则前端 | 主屏极简执行台 + 配置中心（悬停字典提示、无手工甘特拖拽） | 保持极简三方案 + 四段式简报信息架构，新增能力默认折叠 |

## 6. 验收签字栏

| 角色 | 结论 | 备注 |
|---|---|---|
| 后端/数据（Worker-A/B） | [x] 自审通过 | 537/537 黄金校验、57/57 对账、P3 新增测试全绿 |
| 前端（Worker-C） | [x] 自审通过 | 构建 exit 0、67/67 前端测试、P3 VRT 36 项断言 0 error |
| 独立 Reviewer（对抗评审） | [x] 通过（无阻断项） | 残余风险见 Phase 1 已知边界，均已如实披露 |
| 用户/产品验收 | [ ] 待签字 | 建议按第 1–2 节命令复跑并查看 `docs/v2_p3/vrt/` 截图 |
