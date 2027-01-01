# SCM v2 P3-4 终极深度体检与加固报告

> 范围：底层硬编码清零 + 断数仓/0 行空库双混沌 + 1–4 级界面全量真实点击走查 + 全链路逻辑审计。  
> 结论：**全部门禁通过（退出码 0）**；全量 Playwright 走查 544 条断言全绿、29 张截图、非预期 console error = 0、pageerror = 0。

## 1. 本轮新抓出并已根因修复的真实问题

| # | 真实问题（由本轮机械走查暴露） | 根因 | 根因层修复 | 验证/防复发 |
|---|---|---|---|---|
| 1 | 主屏紧急插单/停机弹窗默认交期在 UTC+8 下少 1 天（计划开始 2027-01-04 +2 天应为 2027-01-06，实际会得到 2027-01-05） | `frontend/src/utils/v2Api.ts` 的 `addDays` 用本地午夜 `new Date(...T00:00:00)` 再 `toISOString()`，UTC+8 被转成前一日 | 改为严格解析 `YYYY-MM-DD` + `Date.UTC` 纯日期算术，无时区偏移 | `v2_full_chain_audit.mjs` 断言动态推导出 2027-01-06/07/08；`test_v2_p3_4` 静态防复发守卫 |
| 2 | 0 行空库页面的「重新检查」按钮 2 分钟内点击不发 HTTP 请求（缓存返回旧空数组） | `fetchV2Scopes` 调 `apiGet('/v2/planning/scopes')` 默认走 `apiGet` 120s GET 缓存，空态重试被缓存吞掉 | 范围发现接口改为 `{ noCache: true }`，保证空态/错误态重试真实请求后端 | 走查断言点击后 `network.v2` 计数递增；`test_v2_p3_4` 静态守卫 |
| 3 | 配置中心执行写操作（保存字典草稿/控制面版本）偶发 `500 database is locked` | ① `ensure_v2_control_plane_schema` / `ensure_planning_store_schema` 每次调用都执行 `CREATE TABLE IF NOT EXISTS`，高频只读/并发请求放大 SQLite DDL 写锁竞争；② 本地审计态旧后台外部信号刷新任务（启动 45s 后）在单文件 SQLite 上并发长事务 | ① 表已齐全时先查元数据快速返回，不再重复 DDL；② 本地审计服务器用既有环境开关 `PLATFORM_DISABLE_EXTERNAL_REFRESH=1` 隔离旧后台外部刷新任务（未改业务代码） | `test_v2_schema_ensure_fast_path_avoids_ddl_on_hot_path` 用 SQLite trace 断言零 `CREATE TABLE`；全套走查无 500 |
| 4 | 0 行空库/无生效字典时 30 天试算可能返回 `0.0/0.0` 误导值；前端字典弹窗未区分 `no_data` | 预览服务缺省快照日写死、无数据时用 0 兜底；前端把 `null` 直接 `Number()` | 新增 `v2_time.today_utc8_iso()` 与动态 `resolve_snapshot_date`；无数据返回 `old/new/delta=None, by_item={}, no_data=true, reason/message`；前端显式展示无数据提示、禁用「确认生效」；工作台对 `data_available=false` 展示专门空数据卡片 | 混沌测试断言 `"0.0" not in json`、`no_data=true`；走查 state3 覆盖 `v2-no-data-context` / `v2-dict-preview-nodata` |
| 5 | 用户点名 4 处隐蔽写死夹具日期/批次号 + 宽泛异常静默回退 | 个人经验/历史演示惯性写死 2026-12/2027-01 日期、`FAC01/CUST-A-02` | 动态 UTC+8 日期、动态数仓最新发运日、宽泛 `except` 回退删除改为受控错误；前端示例/placeholder 泛化 | `test_v2_p3_4` 静态扫描 v2 源码（服务/路由/warehouse_client/前端 V2 页面）：魔术日期 0、夹具编码 0、静默 `except:return []/{}` 0 |

**遗留观察（未改动冻结黄金真值，如实披露）**：主屏「换型」指标 `DictTip` 使用 `termCode=changeover_standard`，但冻结黄金字典 `pg_cfg_business_dictionary.json` 仅 6 条（`otif_rate`、`inventory_dos_days`、`usable_available_qty`、`net_requirement_qty`、`profit_amount_nullable`，含 `otif_rate` v2 草稿），不包含 `changeover_standard`。当前界面按通用字典口径兜底显示「业务数据字典」提示且不崩溃；建议后续在配置中心补录该术语。未修改黄金真值去迁就代码。

## 2. 四项收口任务完成情况

### 2.1 底层硬编码清零
- 新增 `backend/app/services/v2_time.py`（`UTC8` / `today_utc8_iso`）。
- `v2_planning_engine.py`：`build_planning_context` 的 `history_start/history_end` 改为由 `snapshot_date` 动态推导（校验 `start <= end`）；删除控制面宽泛 `except` 回退。
- `v2_scenario_planners.py`：`preview_formula_version_30d(snapshot_date=None)` 动态解析快照日并处理 `no_data`。
- `v2_business_dictionary.py`：新增 `resolve_snapshot_date`（显式日期→最新发运日→UTC+8 今日）；`create_dictionary_version`/`create_dictionary_draft_with_preview`/控制面版本 `effective_from` 缺省均走 UTC+8；草稿先试算预览再写 PG，断数仓不留半成品草稿。
- `v2_ui` 前端示例泛化（不含 `2026-12-*`/`2027-01-*`/`B-RM01-2606`/`CUST-KA-01`），客户编码 placeholder 改为「可选，如客户编码」，并补 `data-testid="v2-rush-customer"`。
- 全量复扫文件：`backend/app/services/v2_*.py`、`backend/app/api/routers/v2_*.py`、`backend/app/db/warehouse_client.py`、`frontend/src/pages/V2*.tsx`、`frontend/src/utils/v2Api.ts` → 0 命中。

### 2.2 断数仓 + 全表 0 行空库双混沌
- 测试文件：`backend/tests/test_v2_p3_4_chaos_zero_data_and_no_hardcoding.py`，共 5 项：
  1. 静态硬编码/静默空兜底扫描 + UTC+8 + 前端 `addDays`/`fetchV2Scopes` 防复发守卫；
  2. `ensure` 快路径不重复 DDL 的 SQLite trace 棘轮；
  3. 默认日期动态（非夹具日期）；
  4. **断数仓**（`SCM_DATA_SOURCE=doris`, `DORIS_HOST=127.0.0.1`, `DORIS_PORT=19999`）：`/planning/scopes`、`/planning/context`、`mode-switch`、`exception`、`exception/export`、`dictionary/terms/otif_rate/preview`、`dictionary/terms/otif_rate/drafts` 全部 503 `WAREHOUSE_UNAVAILABLE`、`data=null`、白话提示含「不会回退」且无 `plans/work_order_package`；失败草稿不落 PG（字典仍 6 条、控制面仍 4 条）；PG-only 接口仍受控工作；无 Key AI 200 降级；
  5. **全表 0 行空库**：9 张 Doris CSV 仅表头 + 全新内存 PG；scopes `[]`；context `data_available=false`、`baseline_kpi=null`、无 items/baseline；模式切换/异常/导出/空基线均受控 422 且不建版本/不写基线；控制面/字典/规则读取 200 空；试算 `no_data=true`、`old/new/delta=None`、`"0.0" not in json`；AI 无 Key 200 降级；空上下文交给确定性求解器不崩且 `profit_amount_nullable=null`。

### 2.3 1–4 级界面全量逐点走查与全链路逻辑审计
- 脚本：`frontend/scripts/v2_full_chain_audit.mjs`
- 结果：`docs/v2_p3/full_audit_vrt/full_audit_result.json`
- 最终实跑：`passed=true, assertions=544, checks=544, screenshots=29, console_errors=0, page_errors=0, expected_network_console_errors=12`（12 条均为 Chromium 对预期 503 的原生 `Failed to load resource` 消息，已单独归类，不混入非预期 console error）。
- 五种状态真实服务：
  - normal `127.0.0.1:8011`：local 数仓黄金夹具 + 独立 PG 副本；
  - disconnected `127.0.0.1:8012`：`SCM_DATA_SOURCE=doris` + `DORIS_HOST=127.0.0.1` + `DORIS_PORT=19999`；
  - zero `127.0.0.1:8013`：9 表 0 行 + v2 PG 四表 0 行；
  - nokey `127.0.0.1:8014`：显式 `LLM_API_KEY=DEEPSEEK_API_KEY=OPENAI_API_KEY=''`；
  - invalid：normal 上真实空/非法表单提交与负面 API。
- 审计环境开关（均为仓库既有环境变量，不改业务逻辑）：`PLATFORM_BOOTSTRAP=blank`、`PLATFORM_DISABLE_STARTUP_WARMUP=1`、`PLATFORM_DISABLE_EXTERNAL_REFRESH=1`。

#### 逐级点穿矩阵与实测结果

| 层级 | 走查对象（真实点击/请求） | 关键闭环结果 |
|---|---|---|
| 1 级：主入口与导航 | `/v2` 工作台 ↔ `/v2/config` 配置中心往返；顶栏动态范围；多范围切换控件 | 顶栏显示动态 `T_GD01 / FAC01` 与计划期 `2027-01-04 ~ 2027-01-17`；互跳返回成功；路由拦截双范围验证下拉切换触发 context 请求携带新 tenant/factory |
| 2 级：执行台交互 | SKU 下拉 6 项逐一切换；MTS↔MTO 快切；3 类异常入口（紧急插单/产线停机缺人/来料质检不合格）；方案卡 A/B/C 与简报 tab A/B/C 逐一点选 | SKU 状态 `当前 MTS/MTO · 预测权重` 与后端 context 一致；**MTO 预测权重 0 / 预测驱动工单 0 / 安全库存 0 / 计划产出 0；MTS 预测权重 1 / 预测驱动 1 / 安全库存 120 / 计划产出 80**（v2→v3）；紧急插单 120 箱/2027-01-06/SO-2611/CUST-KA-01 → A/B/C 三方案推荐 C；停机 LN-02 2027-01-07~08 → 停机窗口产出 0、方案 B 顺延 `SO-2610:155`；来料拒收 RM-01/`B-RM01-2606`/600kg → 重排前缺口 `171.52kg`、拒收批次 REJECTED、零领料；卡片 KPI 与四段式简报逐项等于接口 JSON |
| 2 级：配置中心 | 4 个控制面域；字典表全行；规则卡 SOFT 默认 + HARD 特例；锚点导航 | 4 域 ACTIVE/DRAFT/ARCHIVED 表格与后端一致；字典 6 行逐行打开/关闭编辑弹窗；规则卡展示 `EXP-DEFAULT-SOFT-01` SOFT/ACTIVE 与 `EXP-GS06-R01` HARD + 人工显式升格特例说明 |
| 3 级：弹窗/浮层/导出 | 5 个指标 `?` 悬停；一句话录入异常（示例快捷填入 + 手填 + mock 解析 + 人工确认喂给 `/v2/planning/exception`）；导出；控制面新建弹窗；字典试算弹窗；一句话沉淀经验弹窗；规则冲突预检/一键生效 | 4 个字典术语悬停读取 `cfg_business_dictionary`（中文名/白话/版本 v1），换型兜底不崩；AI 草案确认请求 `source_channel=AI_CONFIRMED` 且不含 KPI/plans 字段，确定性引擎返回三方案；**下载 `SCM_v2_标准工单包_方案B.json` 29109 字节、26 张工单、`external_write_performed=false`、`profit_calculation_performed=false`、`profit_amount_nullable=null`**，与导出接口返回逐字节一致；字典 `otif_rate` 试算 **0.9→0.875 / delta -0.025 / -2.50pp**（窗口 2026-12-05~2027-01-03），未勾选确认时按钮禁用，勾选后保存草稿并生效为 v3 ACTIVE；控制面 PLANNING_MODE 新建 DRAFT v4 生效为 ACTIVE；AI 经验规则 mock 编译 `SOFT/权重40/PASSED`，确认保存为 `SOFT/DRAFT/PASSED`（不自动生效），随后 4 张规则卡逐一冲突预检 PASSED，新规则一键生效 SOFT/ACTIVE，HARD 特例一键生效 HARD/ACTIVE |
| 4 级：异常/负面链路 | 断数仓 503（1440×900 + 1280×800，工作台/配置中心 + 重试）；0 行空库（工作台/配置中心空态 + 重试 + 返回链路 + has-scope 但 0 事实上下文）；无 Key AI 降级；空/非法表单；负面 API | 断数仓全部 v2 请求均 503：1440 共 8 次、1280 共 4 次，全部 `all_503=true`，受控错误卡含「数仓服务暂不可用…不会回退…」，重试真实重发且按钮不死；空库 scopes=[]，空态「不会自动填充任何演示账套」，重试真实请求并保持空态，空数据上下文显示 `v2-no-data-context` 且不渲染假三方案；无 Key AI 解析/规则编译均 HTTP 200 `degraded=true, draft=null`、分别提示 API Key 与「不自动生成/保存/生效」且规则数量不变；手动异常弹窗原生校验 `:invalid` 拦截且 0 POST；AI 异常/规则/控制面非法 JSON/字典空公式均前端拦截且 0 请求；负面 API 全部 422：`PLANNING_EXCEPTION_ERROR`、FastAPI validation error、`CONTROL_PLANE_ERROR`、`AI_RULE_INPUT_ERROR`，无 500/无堆栈 |

#### 视觉回归（VRT）核验
- 截图目录：`docs/v2_p3/full_audit_vrt/`（29 张 PNG + `full_audit_result.json`）。
- 覆盖视口：1440×900 与 1280×800；覆盖 1–4 级页面/弹窗/异常态。
- Reviewer 核验（脚本布局断言 + 逐张目视）：
  - 所有页面无横向溢出（`assertLayout` 全绿），三方案卡片无重叠，弹窗完整在视口内无截断；
  - 无空白截图（29 张图像均值/方差检查均正常）；
  - 无「白盒 / 沙盘 / 利润计算」受限词；
  - 关键前后变化：修复 `addDays` 后紧急插单默认交期/弹窗日期与黄金 `2027-01-06` 对齐；0 空库「重新检查」从“无网络请求”变为真实发出 `GET /v2/planning/scopes` 200 并保持空态；断数仓两视口均显示受控红框错误卡而非空白页/演示数据；配置中心字典试算弹窗完整展示 `0.9000 / 0.8750 / -0.0250 / -2.50 pp` 与未勾选禁用的确认按钮；规则激活后卡片状态流转为 ACTIVE。
  - `changeover_standard` 悬停兜底画面（`L3_dict_tooltip_1440x900.png`）确认无错位/截断，仅显示通用字典说明。

## 3. 全量门禁实跑日志（原始退出码 0）

| 门禁 | 实际命令（工作目录 `E:\p0_3_final_repo`） | 原始输出摘要 | 退出码 |
|---|---|---|---|
| 黄金校验器 | `E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\verify_golden_kit.py` | `VERIFY_GOLDEN_KIT: PASS (checks=537, errors=0)` | 0 |
| GS 对账器 | `E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\gs_reconciler.py` | `GS_RECONCILIATION: PASS scenarios=7 checks=57 passed=57 failed=0` | 0 |
| v2 后端全量单测 | `E:\new\.venv\Scripts\python.exe -m pytest --noconftest -p no:cacheprovider backend\tests\test_v2_p1_1_warehouse_and_seed_gate.py ... backend\tests\test_v2_p3_4_chaos_zero_data_and_no_hardcoding.py -q` | `.............................................. [100%]`（10 文件 46 项全绿） | 0 |
| P3-4 混沌/硬编码守卫单独跑 | `E:\new\.venv\Scripts\python.exe -m pytest --noconftest -p no:cacheprovider backend\tests\test_v2_p3_4_chaos_zero_data_and_no_hardcoding.py -q` | `..... [100%]`（5 项通过） | 0 |
| 关键棘轮 | `set PYTHONPATH=E:\p0_3_final_repo\backend && E:\new\.venv\Scripts\python.exe -m pytest --noconftest -p no:cacheprovider backend\tests\test_wave0_ratchets.py backend\tests\test_wave17_frontend_engineering_ratchet.py backend\tests\test_wave24_backend_service_size_ratchet.py backend\tests\test_wave35_no_silent_except_pass.py backend\tests\test_wave36_frontend_ssot_redlines.py backend\tests\test_wave58_phase1_p0_security_and_pg16_gate.py -q` | `....................... [100%]`（23 项通过） | 0 |
| 前端构建 | `cd /d E:\p0_3_final_repo\frontend && npm run build` | `✓ built in 9.95s` | 0 |
| 前端测试 | `cd /d E:\p0_3_final_repo\frontend && npm test` | `# tests 67 / # pass 67 / # fail 0` | 0 |
| 1–4 级全链路审计 | `cd /d E:\p0_3_final_repo\frontend && node scripts/v2_full_chain_audit.mjs` | `FULL_CHAIN_AUDIT_RESULT={"passed":true,"assertions":544,"checks":544,"screenshots":29,"console_errors":0,"page_errors":0,"expected_network_console_errors":12,"states":["normal","disconnected","zero","nokey","invalid"]}` / `FULL_CHAIN_AUDIT_EXIT=0` | 0 |

## 4. 分工与改动文件清单（无越权交叉修改）

| 角色 | 文件 | 说明 |
|---|---|---|
| Lead | 契约核对、报告、门禁汇总 | `docs/v2_p3/P3_4_Final_Audit_Report.md` |
| Worker-A（后端/数据） | `backend/app/services/v2_time.py`（新） | UTC+8 日期工具 |
| Worker-A | `backend/app/services/v2_planning_engine.py`、`v2_scenario_planners.py`、`v2_business_dictionary.py`、`v2_control_plane.py`、`v2_planning_service.py`、`v2_ai_copilot.py`、`v2_schema.py` | 动态日期/快照日、去宽泛回退、no_data、DDL 快路径 |
| Worker-A | `backend/app/api/deps.py`、`backend/app/api/routers/v2_planning.py`、`v2_control_plane.py` | 受控 503 `WAREHOUSE_UNAVAILABLE`、data_available/message、日期默认 None |
| Worker-A | `backend/tests/test_v2_p3_4_chaos_zero_data_and_no_hardcoding.py`（新） | 硬编码守卫 + 断库/0 行空库混沌 + DDL 快路径棘轮 |
| Worker-B（前端/可视化） | `frontend/src/utils/v2Api.ts`、`frontend/src/pages/V2WorkbenchPage.tsx`、`frontend/src/pages/V2ConfigCenterPage.tsx` | addDays UTC、scope noCache、泛化示例、空数据/no_data UI |
| Worker-B | `frontend/scripts/v2_vrt_after.mjs`、`v2_vrt_p3_after.mjs`（CUST 选择器同步） | 兼容性更新 |
| Worker-B/Reviewer | `frontend/scripts/v2_full_chain_audit.mjs`（新） | 五态 1–4 级真实点击审计 |
| Reviewer | `docs/v2_p3/full_audit_vrt/`（29 图 + JSON） | 视觉与逻辑证据 |

## 5. 残余风险与待验证项（说真话）

1. **真实 Docker Doris 联调**：本机 Docker daemon 仍未启动（前置 P3-2 已记录；未伪造真库成功日志），`SCM_DATA_SOURCE=doris` 真库端到端仍需本机启动 Docker Desktop 后执行 `python infra/doris/load_golden_to_doris.py` 一行验证；本轮 `doris` 模式仅验证断连 503 混沌路径。
2. **`changeover_standard` 字典术语缺失**：冻结黄金字典 6 条不含该术语，主屏悬停显示通用字典说明（未崩溃）；建议配置中心后续补录，未改冻结黄金真值。
3. **本地 SQLite 单文件后台刷新**：旧版 `_external_refresh_loop` 在启动 45s 后可能发起网络刷新并在 SQLite 单文件上产生长写事务；本地审计/演示通过既有 `PLATFORM_DISABLE_EXTERNAL_REFRESH=1` 关闭该后台任务，生产 PG 不受 SQLite 单写锁限制。`v2_schema` 已修复高频 DDL 写锁放大问题并有棘轮守卫。
4. **浏览器原生 503 控制台消息**：断数仓态 Chromium 会为预期 503 打印 `Failed to load resource`（共 12 条），已归类为 `expected_network_console_errors`，非预期 `console_errors=0`、`page_errors=0`。
5. **真实 LLM Key 联网冒烟**：无 Key 降级路径已真实走查 + mock 成功路径已走查；真实外部 Key 联网调用受密钥条件限制未实跑。
6. 既有历史非 v2 基线问题（如 wave66 历史 `cache.py` 导入问题）本轮未触碰，不属于 P3-4 v2 范围。

## 6. 推送命令（Windows `cmd.exe` 单行）

```bat
cd /d E:\p0_3_final_repo && git push repo222 main
```
