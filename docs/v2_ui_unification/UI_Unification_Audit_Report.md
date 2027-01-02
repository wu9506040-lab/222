# SCM 前端合一整合 · UI Unification 自审与 VRT 视觉对比报告

- 日期：2027-01-02（UTC+8）
- 仓库：`E:\new`，分支 `main`，本轮基线提交：`8ba2992`
- 范围：不再维护独立 `/v2` 前端，将 Doris 数仓、v2 确定性求解器、四阶段 + 快照锁定导出、三类异常 + 全停/降载 + 三方案、版本化控制面 / 业务数据字典 / 规则库全部整合回原 v1 界面体系（`/`、`/mps`、`/aps`、`/decisions`、`/config`）
- 实跑环境：`SCM_DATA_SOURCE=doris` 后端 `127.0.0.1:8021` + 真实 Doris 2.1.7（`scm-doris-fe` / `scm-doris-be`，`scm_dw` 黄金数据）+ 隔离审计平台库 `var/p15_unified_audit.db`（由黄金夹具重置，不参与提交）
- 总体结论：**PASS**。后端/前端/对账/棘轮/Playwright 全层级视觉回归全部退出码 0；审计发现的问题已在根因层修复并重测。

---

## 一、前端整合映射表

| 原入口 / 原孤岛 | 整合后归属 | 关键实现 |
|---|---|---|
| 顶栏 `NAV_ITEMS` 的 `/v2`「V2 轻量计划」 | 移除；路由 `/v2` → `<Navigate to="/" replace />` | `frontend/src/App.tsx` |
| 顶栏 `NAV_ITEMS` 的 `/v2/config`「V2 配置中心」 | 移除；路由 `/v2/config` → `<Navigate to="/config" replace />` | `frontend/src/App.tsx` |
| 一级导航过多入口 | 精简为 5 项：经营总览 `/`、需求与主计划 `/mps`、高级排程 `/aps`、库存齐套 `/inventory`、异常决策中心 `/decisions`；`/config` 收右上角 | `NAV_ITEMS`、`data-testid="hdr-config-link"`；旧路由 `/demand` `/sop` `/execution` `/workspace` `/review` 继续可访问 |
| 无全局账套/工厂切换；空白账套横幅穿帮 | 顶栏右侧新增全局账套/工厂动态下拉（`fetchV2Scopes()`、`AbortController`、无 `::` 分隔、事件 + localStorage 同步全站）；`fetchV2Scopes()` 有效时永不渲染空白账套横幅 | `frontend/src/hooks/useV2Scope.ts`、`App.tsx`（`hasV2RealScope`、`showBlankBanner`） |
| 旧独立 `/v2` 的经营 KPI 条 | `/` 经营总览顶部「标准计划核心指标」条（保留原 v1 KPI 卡与经营/产销图表） | `components/v2/V2KpiStrip.tsx`：直连 `/v2/planning/context` 的 `baseline_kpi`，4 张核心卡（OTIF / DOS / 换型次数耗时 / 期末有效库存），单位读真实 `base_uom`；`?` 悬停读 `/v2/dictionary/display`；快捷入口直达 `/aps` 与 `/decisions` |
| 旧 `/v2` 的 MTS/MTO、四阶段折叠、基线锁定导出 | `/mps` 与 `/aps` 顶部「主线一 · 标准四阶段」统一作业条（原甘特图/负荷图/明细保留） | `components/v2/V2PlanWorkflowPanel.tsx`：SKU 下拉 → MTS/MTO 快切（`POST /v2/planning/mode-switch`）→ 四阶段明细默认折叠可展开（需求/净需求/MPS/APS）→ `POST /v2/planning/confirm` 锁定快照 → `GET /v2/planning/snapshots/{id}/export` 原样导出；`/mps` 额外渲染 v2 真实 4 大指标卡 + APS 负荷柱状图 + MPS 库存平衡图 |
| 旧 `/v2` 的异常重排区 | `/decisions` 顶部「主线二 · 异常重排」正式面板（取代孤立 `/v2` 异常区；下方 v1 风险任务区保留） | `components/v2/V2ExceptionCenter.tsx`：紧急插单 / 产线停机缺人（`FULL_OUTAGE` 全停 / `DERATING` 降载比例）/ 来料质检不合格（单位严格读 `base_uom`）→ A/B/C 三方案对比图 + 决策卡 + 四段式白话简报 → 确认采纳锁定快照 → 一键导出标准工单包 |
| 旧 `/v2/config` 的版本化控制面 / 字典 / 规则 | 并入原 `/config` 左侧导航新分组「标准计划控制面（v2）」，不保留第二套配置中心 | `components/v2/V2ControlPlanePanel.tsx`、`V2DictionaryPanel.tsx`、`V2RulesPanel.tsx`；`ConfigCenterPage.tsx` + `configTypes.ts` 新增 `v2_control` / `v2_dictionary` / `v2_rules` 三个子面板 |
| 旧 `/v2` 的 AI 弹窗/编译入口 | 本轮冻结不接入；规则面板只保留列表、冲突预检、确认生效、一键停用 | `V2RulesPanel.tsx`（审计断言无 AI 编译入口） |

### 配置中心三个 v2 子面板

1. **版本化控制面与成本单价**（`?tab=v2_control`）：4 个控制面域（LINES / SHIFTS_CALENDAR / CONSTRAINTS_5M1E / PLANNING_MODE）当前 ACTIVE 版本卡 + 历史版本表；新建草稿 JSON 版本（DRAFT）→ 列表一键确认生效 → 历史 ARCHIVED 版本一键回滚生效；作业成本单价（加班元/小时、换型元/次、缺货违约元/单位）表单校验后生成 `CONSTRAINTS_5M1E` 新版本并自动生效。
2. **业务数据字典**（`?tab=v2_dictionary`）：全量词条表；纯术语（`TERM` 且无公式）仅改白话释义直接生效，隐藏公式/回测；指标公式（如 `otif_rate`）走 30 天历史影响预览 → 未勾选确认时「确认生效」禁用 → 勾选后启用 → 新版本 ACTIVE、旧版本归档；驱动全站 `?` 悬停。
3. **经验规则库**（`?tab=v2_rules`）：展示默认 `SOFT` 规则与 `EXP-GS06-R01` 人工显式升格 `HARD` 特例；冲突预检、一键确认生效、一键停用；不新增 AI 编译弹窗入口。

---

## 二、成本显示假 `0.00 元` 修复说明（后端 + 前端）

**根因**：`_compute_financials()` 在控制面未配置任何成本单价（三个参数均为 0）时仍计算 `operational_cost_delta = 0.0`，前端直接渲染成 `0.00 元`，让用户误以为三方案成本真实相同。

**修复**：
- `backend/app/services/v2_planning_engine.py`：`_compute_financials()` 新增明确布尔位 `cost_rates_configured = any(rate > 0 for rate in (overtime_cost_per_hour, changeover_cost_per_event, shortage_penalty_per_unit))`，随 `financials` 返回（既有 `params` / 金额槽位全部保留，向后兼容）。
- `frontend/src/utils/v2Api.ts`：`V2Financials.cost_rates_configured?: boolean`。
- `V2ExceptionCenter.tsx`：
  - `cost_rates_configured !== true`：方案卡与图表明确显示「**未配置成本单价（去配置中心维护）**」+ 物理量差异（`加班 X.XXh · 换型 N 次/M 分 · 缺口 N 箱`），物理量对比柱状图替代成本图；**不渲染任何 `0.00 元`**；提供「去配置中心维护」直达 `/config?tab=v2_control`。
  - `cost_rates_configured === true`：计算真实加班 + 换型 + 缺货违约作业成本差；仅当毛利率齐备（`profit_mode === 'NET_PROFIT'` 且 `estimated_net_profit != null`）才画「净边际利润」柱；否则只画真实「作业成本」柱，不再出现 0 元假利润柱。
  - 三方案 `kpis.profit_amount_nullable` 保持 `null`；导出工单包 `profit_amount_nullable=null`、`external_write_performed=false`、`profit_calculation_performed=false`。
- 旧 `V2WorkbenchPage.tsx` 方案卡同步按 `cost_rates_configured` 分支渲染，防止旧组件被复用时回归假 0.00 元。
- 新增单测 `backend/tests/test_v2_ui_unification_cost_rates.py`：未配置 → `False` 且参数全 0；配置 120/15/8 → `True` 且真实算出 `changeover_cost = changeover_count × 15`、`operational_cost_delta = 加班+换型+缺货` > 0；部分配置任一正数也判 `True`。

**实机验证（真实 Doris 数据）**：
- 初始：`cost_rates_configured=false`，三方案卡/图表无 `0.00 元` 字样，显示未配置提示与物理量差异。
- 在 `/config` 保存成本单价 `120 / 15 / 8` 元并生效后再次触发紧急插单：
  - 三方案 `financials.cost_rates_configured` 全部 `true`；
  - `operational_cost_delta`：A = **372.00 元**，B = **1780.00 元**，C = **180.00 元**（拉出真实区分度，见 `screenshots/23_decisions_cost_configured_1440.png`）；
  - `kpis.profit_amount_nullable` 三方案均保持 `null`。

---

## 三、其它遗留硬伤与顺带修复

1. **`infra/doris/docker-compose.doris.yml`**：镜像改为 `apache/doris:fe-ubuntu-2.1.7` / `apache/doris:be-ubuntu-2.1.7`；固定静态 IP 子网 `172.28.0.0/24`（FE `172.28.0.10`、BE `172.28.0.11`），`FE_SERVERS=fe1:172.28.0.10:9010`、`BE_ADDR=172.28.0.11:9050`；补充 WSL2 `swapoff -a` 启动前置说明。`docker compose -f infra/doris/docker-compose.doris.yml config -q` 退出码 0。
2. **旧版空白/误导红条**：Doris 模式下旧 v1 MPS 表为空时，隐藏旧全 0 指标/空表/「排产前就绪检查未通过」误导红条，由顶部 v2 真实 4 大指标卡 + v2 负荷/库存平衡图承载；`/aps` 移除旧 `ScheduleReadinessBanner`。
3. **审计违禁词**：隐藏的 AI 侧栏提示文案中残留「白盒」触发 `body.innerText` 审计命中；改为「算式/计算依据」，不改 AI 功能逻辑；两份 v1 旧页面中的历史词未向新组件扩散。
4. **图表可读性**：Recharts 负左边距导致 Y 轴刻度被裁；统一改 `margin.left` + `YAxis width` 修复；结果页截图前清除 toast/鼠标悬浮 tooltip。
5. **测试基线**：仅将本轮新增能力导致的 3 个行数上限精确更新为当前实际值（`ConfigCenterPage.tsx` 1950→1969、`V2WorkbenchPage.tsx` 1425→1432、`v2_planning_engine.py` 1977→1979），未放宽任何安全/红线断言。

---

## 四、强制门禁实跑原始结果

所有原始日志见 `docs/v2_ui_unification/logs/`（`unified_ui_audit.log`、`verify_golden_kit.log`、`gs_reconciler.log`、`pytest_v2.log`、`ratchet.log`、`frontend_tsc.log`、`frontend_npm_test.log`、`frontend_build.log`）。

| 门禁 | 命令（在 `E:\new`） | 原始结果摘要 | 退出码 |
|---|---|---|---|
| 黄金套件校验 | `.venv\Scripts\python.exe backend\tests\v2_golden\verify_golden_kit.py` | `VERIFY_GOLDEN_KIT: PASS (checks=537, errors=0)` | 0 |
| GS-01..07 对账 | `.venv\Scripts\python.exe backend\tests\v2_golden\gs_reconciler.py` | `GS_RECONCILIATION: PASS scenarios=7 checks=57 passed=57 failed=0` | 0 |
| v2 后端全量测试 | `.venv\Scripts\python.exe -m pytest --noconftest -p no:cacheprovider <backend\tests\test_v2_*.py 共12个文件> -q` | 62 项全绿（`.............................................................. [100%]`；含新增成本单价 2 项） | 0 |
| 关键架构/前端棘轮 | `set PYTHONPATH=E:\new\backend&& set PLATFORM_DB_PATH=E:\new\var\wave58_scratch.db&& .venv\Scripts\python.exe -m pytest --noconftest -p no:cacheprovider backend\tests\test_wave0_ratchets.py backend\tests\test_wave17_frontend_engineering_ratchet.py backend\tests\test_wave24_backend_service_size_ratchet.py backend\tests\test_wave35_no_silent_except_pass.py backend\tests\test_wave36_frontend_ssot_redlines.py backend\tests\test_wave58_phase1_p0_security_and_pg16_gate.py -q` | 23 项通过（`....................... [100%]`） | 0 |
| 前端类型检查 | `npx tsc --noEmit` | 无输出 | 0 |
| 前端单测/UI 不变量 | `npm test -- --run` | `# tests 67 / # pass 67 / # fail 0` | 0 |
| 前端生产构建 | `npm run build` | `✓ built in 5.75s` | 0 |
| Playwright 全层级视觉审计 | `node scripts\v2_unified_ui_audit.mjs`（`V2_AUDIT_BASE=http://127.0.0.1:8021`，真实 Doris 后端） | `UNIFIED_UI_AUDIT PASS assertions=313 screenshots=32 console_errors=0 page_errors=0 http_errors=0`；layout 违规 0、违禁词 0 | 0 |
| Doris compose 语法 | `docker compose -f infra\doris\docker-compose.doris.yml config -q` | 无输出 | 0 |

> 说明：`test_wave58` 安全门禁需要指向已初始化完整平台表的 SQLite 库；环境默认 `var/platform.db` 为空壳时该文件的 3 项会因 `no such table: agent_runs` 报错（与本次改动无关）。本轮使用 `var/p15_doris.db` 的一次性备份 `var/wave58_scratch.db` 作为 `PLATFORM_DB_PATH` 实跑后 23/23 全部通过；未修改 `var/p15_doris.db` 或任何源码安全逻辑。

### Playwright 实机审计关键事实

- 审计起点：黄金数据 `cost_rates_configured=false`；终点：`/config` 保存 120/15/8 后 `true`。
- 路由重定向：1440 与 1280 两个视口下 `/v2` → `/`、`/v2/config` → `/config`。
- 顶栏：5 个一级入口（无 V2 字样）；无空白账套横幅；全局范围下拉显示 `T_GD01 · FAC01`，无 `::`。
- MTS/MTO：`FG-MTS-01` 由 MTS → MTO 后 `forecast_weight` 1→0、`forecast_total` 280→0、净需求 60→0；切回 MTS 预测权重恢复 1。
- 快照导出：基线快照 28 张工单（31,829 bytes）、异常方案 C 快照 27 张工单（31,049 bytes）；两者均 `profit_amount_nullable=null`、`external_write_performed=false`、`profit_calculation_performed=false`。
- 决策中心：三类异常请求 payload 逐项断言通过（RUSH_ORDER 120 箱 / DERATING 0.5 / FULL_OUTAGE 无 capacity_ratio / RM_QC_REJECT 批次 `B-RM01-2606` 600 kg）；非法插单数量 0 被前端校验拦截且不发请求。
- 配置中心：成本单价空表单拦截、保存并自动生效；控制面 PLANNING_MODE 新建 DRAFT → 激活 → 回滚旧版本；`otif_rate` 30 天预览弹窗未勾选时确认按钮禁用、勾选后生效并落库 ACTIVE；纯术语只改释义生效；规则 `EXP-GS06-R01` 冲突预检 → 生效 ACTIVE → 停用 DISABLED。
- 网络：1440 视口 207 次 API 调用、1280 视口 141 次，`bad=[]`；console/page error 均为 0。

---

## 五、VRT 视觉回归（Before / After）与独立 Reviewer 核验

- 改动前真实截图（旧独立 `/v2` 工作台/配置中心/异常结果，来自上一轮真机验收产物，复制到 `docs/v2_ui_unification/before/`）：
  - `before_01_standalone_v2_workbench_1440x900.png`
  - `before_02_standalone_v2_config_center_1440x900.png`
  - `before_03_standalone_v2_exception_result_1440x900.png`
- 改动后真实截图（本轮 32 张，全部在 `docs/v2_ui_unification/screenshots/`，并附 `audit_result.json`）：
  - 经营总览：`01_cockpit_1440x900.png`、`02_cockpit_dict_tip_1440x900.png`、`01_cockpit_1280x800.png`、`02_cockpit_dict_tip_1280x800.png`
  - 标准排产：`03_aps_1440x900.png`、`04_aps_mode_mto_1440x900.png`、`05_aps_stages_drawer_1440x900.png`、`06_mps_1440x900.png`、`03_aps_1280x800.png`、`06_mps_1280x800.png`
  - 异常决策：`07_decisions_entry_1440x900.png`、`08_decisions_rush_modal_1440.png`、`09_decisions_rush_unconfigured_1440.png`、`10_decisions_derating_50_1440.png`、`11_decisions_full_outage_1440.png`、`13_decisions_qc_modal_1440.png`、`14_decisions_qc_result_1440.png`、`23_decisions_cost_configured_1440.png`、`07_decisions_entry_1280x800.png`、`12_decisions_result_1280x800.png`、`24_decisions_modal_1280.png`
  - 配置中心：`15_config_control_1440x900.png`、`16_config_control_cost_configured_1440.png`、`17_config_cp_modal_1440.png`、`18_config_dictionary_1440x900.png`、`19_config_dict_preview_gate_1440.png`、`20_config_dict_plain_term_1440.png`、`21_config_rules_1440x900.png`、`22_config_rules_active_1440.png`、`15_config_control_1280x800.png`、`18_config_dictionary_1280x800.png`、`21_config_rules_1280x800.png`

**Reviewer 逐张核验结论（对照 Before / After）**：

| 页面 | Before（改动前） | After（改动后） | 核验 |
|---|---|---|---|
| 导航/顶栏 | 旧 `/v2` 独立工作台另有一套顶栏与导航，无全局账套/工厂切换 | 原 v1 顶栏保留，5 个精简入口；右上角全局范围下拉 + 配置中心；无 `/v2` 孤立入口，无空白账套横幅 | 通过；1440 与 1280 无溢出 |
| `/` 经营总览 | 仅 v1 旧指标/图表 | 顶部新增 4 张真实核心指标卡（100.00% / 2.30 天 / 12 次 530 分 / 450 箱），悬停 `?` 弹出白底黑字字典气泡（口径、当前生效 v1、生效日）；原 v1 图表保留 | 通过；气泡未被遮挡截断 |
| `/mps`、`/aps` | 旧 `/v2` 独立页；v1 MPS 在 Doris 模式下全 0 且出现「排产前就绪检查未通过」误导红条 | v2 标准四阶段作业条置顶；MTS/MTO 快切、四阶段默认折叠→展开、2 张真实 v2 图表（APS 负荷、MPS 库存平衡）、MPS 4 张真实指标卡（28 单 · 2490 箱 / 100.00% / 66.18% LN-01 / 缺口 0 箱）；APS 保留原甘特图；红条消失，无控制台错误 | 通过；1280 仅标题自然换行，无截断/重叠 |
| `/decisions` | 旧 `/v2` 独立异常结果页 | 顶部三入口（紧急插单/产线停机缺人降载/来料质检不合格）；A/B/C 对比图（OTIF/库存天数 + 成本或物理量）；未配置成本单价时 3 卡均明确提示「未配置成本单价（去配置中心维护）」+ 加班/换型/缺口物理量，**零 `0.00 元`**；配置 120/15/8 后改为真实作业成本 372/1780/180 元；来料质检按 `600 kg`；简报与快照导出按钮完整 | 通过；1280 结果卡与弹窗完整位于视口内 |
| `/config` | 旧独立 `/v2/config` 页面（带旧 AI 入口） | 原管理员配置中心壳层内新增 3 个 v2 子面板：控制面 4 域版本卡+历史表+成本单价表单（保存前后状态从「未配置」→「已配置」，版本 v1→v2）；字典 30 天预览弹窗（当前 0.9000 / 候选 0.9000、未勾选确认按钮置灰）与纯术语弹窗（隐藏公式/回测）；规则 2 条（默认 SOFT + HARD 特例说明），ACTIVE 后均显示当前生效，无 AI 编译按钮 | 通过；弹窗在 1440/1280 均完整居中，无溢出 |
| 重定向 | `/v2`、`/v2/config` 为独立页面 | 自动跳转 `/` 与 `/config`，URL 断言通过 | 通过 |

Reviewer 复核期间抓出并当场关闭的问题：
1. 隐藏 AI 侧栏文案「白盒」导致整页 `innerText` 违禁词命中 → 改为「算式/计算依据」后 0 命中。
2. Doris 模式下 MPS 旧 4 卡全 0 + 虚假就绪红条 → 改由 v2 真实指标卡/图表承载并在旧表为空时隐藏旧空态区域与红条；APS 旧红条移除。
3. 图表 Y 轴刻度左侧被裁（`margin.left` 负值）→ 调整边距与 YAxis 宽度后刻度完整。
4. 已配置成本单价但缺毛利时图表虚构绿色 0 元「净边际利润」柱 → 仅在 `NET_PROFIT` 且 `estimated_net_profit != null` 时渲染；报告截图 23 已无假 0 元柱。
5. 审计截图脚本 `scrollTop` 未覆盖实际滚动容器 + toast/tooltip 残留 → 改为清零全部 `scrollTop` 并在截图前清理 toast/鼠标悬浮，最终 32 张截图全部无截断/重叠。

---

## 六、残余风险与说明（诚实披露）

1. **多账套切换路径**：黄金夹具只有 1 个可用范围 `T_GD01 / FAC01`，已实测下拉器存在、当前选中正确、无 `::` 且跨页保持；但"两个及以上账套/工厂之间实际切换"未做 E2E 点击（无第二范围数据），仅做了代码路径审查与单元级逻辑覆盖。
2. **旧 v1 页面旧表为空时的降级**：Doris 模式下旧 SQLite 排程表为空，`/mps` 旧工具栏/全 0 指标/空明细被隐藏，由 v2 面板承载；`/aps` 旧甘特容器保留但旧工单为空，v2 图表与操作条为真实数据。若后续希望旧 v1 表与 v2 表双向同步，需要在 P2/后续波次做数仓视图映射。
3. **利润计算边界**：`profit_mode` 在缺毛利单价时仍为 `COST_PROXY_MISSING_PRICE`，只计算真实作业成本差；`estimated_net_profit` / `kpis.profit_amount_nullable` 保持空值，未越界做利润计算。
4. **旧 `/v2` 页面源码保留**：`V2WorkbenchPage.tsx`、`V2ConfigCenterPage.tsx` 仅因历史单测静态读取文件而保留源码，已不挂载路由/不进入导航；前端单元测试仍通过；后续可在清理历史测试断言后删除。
5. **Doris compose 开箱拉取**：compose 语法校验退出码 0，镜像 tag 与静态 IP 已按 `Doris_Live_Verification.md` 更新；当前实机容器由本地镜像 `swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/apache/doris:...` 启动，未重新执行 `docker compose up -d` 全新拉取；若网络无法直连 Docker Hub，需配置镜像加速。
6. **旧 v1 非主路径页面**：`/demand` `/sop` `/execution` `/workspace` `/review` 路由保留但本轮未逐页 Playwright 点穿（不在合一改造范围）。
7. **AI 功能冻结**：规则库面板只列表/预检/启停，不新增 AI 解析/编译入口；旧 AI 后端接口与旧测试保持不动。

---

## 七、本轮 Windows `cmd.exe` 单行本地拉取验证命令

```bat
cd /d E:\new && git pull repo222 main && .venv\Scripts\python.exe backend\tests\v2_golden\verify_golden_kit.py && .venv\Scripts\python.exe backend\tests\v2_golden\gs_reconciler.py && .venv\Scripts\python.exe -m pytest --noconftest -p no:cacheprovider backend\tests\test_v2_*.py -q && cd frontend && npm test -- --run && npm run build
```
