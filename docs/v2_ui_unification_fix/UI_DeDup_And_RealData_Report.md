# SCM 前端合一回炉报告：去“上下两张皮” + 恢复主线导航 + 全 8 页真实数据驱动

- 基线提交：`d4caec4`（已 `git pull repo222 main`，起点一致）
- 回炉范围：第一阶段恢复导航并清干扰按钮 → 第二阶段 7 大业务页全部接 v2/Doris 真实 `context + stages` 数据、保留 `/config` 整合成果 → 第三阶段全 8 页 Playwright 实机验收与全量门禁
- 本报告与代码、截图、日志同属本次提交；最新 commit hash 见 `git log -1` 及最终交付回复。

## 一、根因与总体修复方案

上轮 `d4caec4` 的退步根因有三处：① `App.tsx` 的 `NAV_ITEMS` 误删 `需求预测 / 产销平衡`；② 旧 v1 页面（`CockpitPage/ApsPage/DecisionCenterPage` 等）仍挂在业务路由上，新 v2 面板只是硬贴在顶部，底部旧图表继续读空旧库，形成“上下两张皮”，并输出 `¥0.0万 / 0 条产线 / 14天准时率 0.0%` 等空壳；③ 顶栏与工具栏残留旧版花哨入口与禁用词。

本轮采用**路由替换、旧源保留**方案根治：

- `App.tsx` 恢复 7 项核心主线导航（经营总览 `/`、需求预测 `/demand`、产销平衡 `/sop`、主生产计划 `/mps`、高级排程 `/aps`、库存齐套 `/inventory`、异常决策中心 `/decisions`），顺序固定；顶栏左侧仅品牌，右侧仅全局账套/工厂下拉、配置中心入口、用户菜单。
- 新增 7 个统一业务页 `frontend/src/pages/v2/Unified*.tsx`，路由直接指向它们；统一通过 `useV2Planning` 同时读取 `GET /api/v1/v2/planning/context` 与 `GET /api/v1/v2/planning/stages`（强传当前 `tenant_id/factory_code`），字典提示统一读 `useV2Dictionary`（`/api/v1/v2/dictionary/display`）。
- 旧 v1 页面源文件（`CockpitPage/DemandPage/SopPage/MpsPage/ApsPage/InventoryKittingPage/DecisionCenterPage`）保留不删、不再被挂载，避免破坏前后端既有静态/棘轮测试断言；`ConfigCenterPage` 及 `/config` 三面板继续使用原组件。
- 根除跨页串联：移除旧 `AiSidebar`、`CommandPalette`、`GlobalSimBar`、天气/雷达抽屉的挂载与顶栏入口，消除隐藏侧栏文本泄漏禁用词及旧交互入口。

## 二、8 个页面逐一去“两张皮”与真实数据接入方式

| 页面 | 路由 / 组件 | 真实数据接入 | 页面保留内容（单套） | 截图（1440 / 1280） |
|---|---|---|---|---|
| 经营总览 | `/` → `pages/v2/UnifiedCockpitPage.tsx` | `/planning/context`（baseline_kpi/items/lines） + `/planning/stages` stage2/stage4 + 字典 | 1 排 4 张 KPI 卡（OTIF 100.00%、DOS 2.30 天、换型 12 次/530 分、可用库存 450 箱，带 `?` 字典悬停）；左图产销平衡趋势（stage2 有效毛需求/计划产出柱 + 期末库存线）；右图各产线每日负荷 vs 净可用（LN-01/02/03，瓶颈 LN-01）；顶部仅“进入高级排程/进入异常处理” | `01_cockpit_1440x900.png` / `01_cockpit_1280x800.png` |
| 需求预测 | `/demand` → `pages/v2/UnifiedDemandPage.tsx` | `/planning/stages` `stage1_demand_sources` + `POST /planning/mode-switch` | 4 卡（MTS 预测合计 1400 箱、在手订单 1475 箱、有效毛需求 2740 箱、MTS/MTO 4/2）；按 SKU 三口径对比图 + 所选 SKU 按日三口径图（默认优先 MTS SKU，下拉切换）；明细表含模式/权重/日均预测/订单/有效毛需求/真实单位，行内 MTS/MTO 直接切换与“去 MPS” | `02_demand_1440x900.png` / `02_demand_1280x800.png` |
| 产销平衡 | `/sop` → `pages/v2/UnifiedSopPage.tsx` | stage1 + stage2 + stage3 + stage4 | 4 卡（总有效需求 2740 箱、总计划产出 2490 箱、总净可用产能工时 228.4 h、平均负荷率 57.21% 瓶颈 LN-01）；供需与产能平衡组合图（有效需求/计划产出柱 + 净可用工时折线）；SKU 明细表（毛需求/净需求/计划产出/供需差/最低期末库存/安全库存/状态） | `03_sop_1440x900.png` / `03_sop_1280x800.png` |
| 主生产计划 | `/mps` → `pages/v2/UnifiedMpsPage.tsx` | stage2 + stage3 + 模式快切 | 顶部唯一一套 SKU + MTS/MTO 快切（预测权重 1↔0、重算刷新）；MPS 周计划生产/毛需求/期末库存柱状图；84 行 SKU×日明细表（净需求/计划生产/预计期末/安全库存/真实单位/状态） | `04_mps_1440x900.png` / `04_mps_1280x800.png` |
| 高级排程 | `/aps` → `pages/v2/UnifiedApsPage.tsx` | stage4_aps 工单/产能/换型/加班 + confirm/export | 顶部操作条（SKU 快切、四阶段折叠、锁定快照、导出工单包）；14 天×3 产线甘特图（28 张真实工单，显示工单号/SKU/数量+base_uom/换型标记，LN-01 9 单、LN-02 9 单、LN-03 10 单）；产线每日负荷 vs 净可用柱状图（可按产线切换）；四阶段明细抽屉默认折叠 | `05_aps_1440x900.png`、`05_aps_load_1440x900.png`、`05_aps_stages_1440x900.png`、`05_aps_snapshot_1440x900.png` / `05_aps_1280x800.png` |
| 库存齐套 | `/inventory` → `pages/v2/UnifiedInventoryPage.tsx` | context.raw_items/raw_batches + stage2 + stage4.raw_material_kitting | 4 卡（成品可用 450 箱、原料合格 2900 kg + 其他单位 1500 套/800 袋、质检隔离/过期拦截 0 批 + FEFO 过期剔除 653.39、齐套率 75.00% 缺口 RM-01）；成品期末库存 vs 安全库存柱状图；原料批次明细表（物料/批次/在库数量/真实单位/QC 状态/效期/已分配/剩余可用/状态，7 批全 AVAILABLE） | `06_inventory_1440x900.png` / `06_inventory_1280x800.png` |
| 异常决策中心 | `/decisions` → `pages/v2/UnifiedDecisionsPage.tsx` | 复用 `V2ExceptionCenter` + `/planning/exception` / `confirm` / `export` | 仅保留 v2 异常主区（3 类触发卡片），彻底移除旧 v1 工具栏与空列表；三方案 A/B/C 卡 + KPI 图 + 成本/物理量对比图 + 四段式白话简报 + 确认锁定/导出；未配置成本单价时显示物理量与“未配置成本单价（去配置中心维护）”，绝无假 0.00 元；配置 120/15/8 后真实区分 372/1780/180 元 | `07_decisions_1440x900.png`、`07_decisions_brief_1440x900.png`、`07_decisions_derating_1440x900.png`、`07_decisions_qc_1440x900.png`、`07_decisions_cost_configured_1440x900.png` / `07_decisions_1280x800.png` |
| 管理员配置中心 | `/config` → `ConfigCenterPage.tsx` | 保留 d4caec4 三面板（版本化控制面/成本单价、业务数据字典、AI 经验规则库） | 4 个控制面版本域卡片（LINES/SHIFTS_CALENDAR/CONSTRAINTS_5M1E/PLANNING_MODE）；成本单价 120/15/8 保存生成 CONSTRAINTS_5M1E v2 并生效；字典公式 30 天预览确认门控；规则库默认 SOFT 规则 + EXP-GS06-R01 HARD 特例与冲突预检；无禁用词残留 | `08_config_1440x900.png`、`08_config_cost_configured_1440x900.png` / `08_config_1280x800.png` |

## 三、旧按钮 / 旧入口清理清单

- 顶栏移除：`天气`、`雷达`、`多因子沙箱`、`AI 助手`、`待确认 0`、⌘K 速查命令面板入口、`GlobalSimBar`、`AiSidebar`、`WeatherCenterDrawer`、`IntelRadarDrawer`；顶栏仅剩品牌 + 账套/工厂下拉 + 配置中心 + 用户菜单。
- 经营总览移除：旧版筛选栏（`粒度/近2年`）、`8周影子PK`、`自定义指标`、旧四张 `¥0.0万` 指标卡、旧“全公司产销平衡大盘（0 线）”。
- 高级排程移除：`沙箱调产`、`急单插队`、`急单CTP秒答`、`版本管理`、`AI 建议`、`异常池`、`自治`、`V/A 分流汇聚`、`商品画像与工艺` 及旧空甘特（`14天准时率 0.0%`、`全厂产线（0 线）`）。
- 异常决策中心移除：`异常决策中心 · 全厂风险统一收口`、`8周滚动仿真`、`跨部门归因记分卡`、`撤销栈`、`拉起多因子沙箱推演`、`异常处置任务`、`客户订单违约雷达` 等旧工具栏与空列表。
- 全 8 页可见文本黑名单 12 词 0 命中（见下方审计断言）。

## 四、回炉自审中抓出并已根因修复的问题

1. **需求页默认 SKU 可读性**：原先默认选首个 SKU（MTO，预测全 0），截图与信息密度差；调整默认优先选 MTS SKU，保持一键可切 MTO。
2. **顶栏账套下拉重复拼接导致截断**：`App.tsx` 将后端 `label = T_GD01 / FAC01` 再拼 `（T_GD01 · FAC01）`，180px 宽度下必然显示省略号；改为直接展示后端 `label`，1440/1280 均完整显示 `T_GD01 / FAC01`。
3. **1280 下 APS 甘特 SKU 编码折行**：窄视口下 `FG-MTS-04` 等被断成两行；新增 `@media (max-width:1360px)` 收窄工单条内边距与字号并保持 SKU/数量不折行，1280 截图恢复单行清晰。
4. **审计截图抓到模式切换中间态与 Toast 遮挡**：首次审计截图在 MTS→MTO→MTS 恢复瞬间抓到旧汇总（1120/2500、3/3）与 loading 占位，以及全局 Toast 覆盖表格；确认后端恢复后汇总为 1400/2740、4/2，为审计脚本增加“等待 loading 消失 + Toast 消失 + 需求汇总恢复基准值”的强断言，并新增四段式简报滚动截图 `07_decisions_brief_1440x900.png`。复核后全部截图无遮挡、无截断、无中间态。
5. **配置中心截图残留决策 Toast**：通过统一的 `cleanForShot()` 等待 Toast 消失后重截，配置中心成本单价前后对比截图干净无遮挡。

## 五、强制门禁实跑原始结果（全部退出码 0）

| 门禁 | 实跑命令（摘要） | 原始结果 / 日志 |
|---|---|---|
| 黄金数据集校验 | `python backend\tests\v2_golden\verify_golden_kit.py` | `VERIFY_GOLDEN_KIT: PASS (checks=537, errors=0)`，exit 0，`logs/verify_golden_kit.log` |
| GS 对账 | `python backend\tests\v2_golden\gs_reconciler.py` | `GS_RECONCILIATION: PASS scenarios=7 checks=57 passed=57 failed=0`，exit 0，`logs/gs_reconciler.log` |
| 后端 v2 单测 | `.venv\Scripts\python.exe -m pytest backend\tests\test_v2_*.py -q` | `62 dots [100%]`，exit 0，`logs/pytest_v2.log` |
| 关键棘轮 | `PYTHONPATH=E:\new\backend PLATFORM_DB_PATH=E:\new\var\wave58_scratch.db .venv\Scripts\python.exe -m pytest test_wave0/17/24/35/36/58 -q` | `23 dots [100%]`，exit 0，`logs/pytest_ratchet.log` |
| 前端类型检查 | `npx tsc --noEmit` | exit 0（无输出），`logs/frontend_tsc.log` |
| 前端单测 | `npm test -- --run` | `# tests 67 / # pass 67 / # fail 0`，exit 0，`logs/frontend_npm_test.log` |
| 前端构建 | `npm run build` | `✓ built in 4.17s`，exit 0，`logs/frontend_build.log` |
| 全 8 页 Playwright 实机审计 | `node scripts\v2_unified_ui_audit.mjs`（clean DB 重置后实跑） | `UNIFIED_UI_AUDIT PASS assertions=467 screenshots=24 console_errors=0 page_errors=0 http_errors=0 forbidden=0`，exit 0，`logs/unified_ui_audit.log`、`screenshots/audit_result.json` |

### 审计脚本关键断言摘要（`audit_result.json`）

- 1440×900 与 1280×800 双视口均遍历 8 路由；顶栏 7 项导航文案/路径顺序完全匹配；通过顶栏真实点击验证 `需求预测`、`产销平衡` 直达；`/v2`、`/v2/config` 重定向验证通过。
- 1440 视口共 104 次 `/api/` 请求、1280 视口 49 次 `/api/` 请求，非预期 4xx/5xx 均为 0；console/page error 均为 0；所有页面横向溢出检查 `ok=true`。
- 黑名单 12 词全 8 页 0 命中；旧版顶栏/工具栏/空壳文案额外显式断言全部通过。
- 交互实测通过：需求页 SKU 下拉 → 行内 MTS→MTO→MTS 模式切换（切回后汇总严格恢复 `1400/2740/4 / 2`）；MPS 页 MTS/MTO 快切（预测权重 0.0↔1.0）；APS 14 天甘特 28 张工单、LN-02 负荷切换、四阶段 Tab 全量校验、FastAPI 确认锁定快照 `SNP-*` 与导出；工单包下载 31,829 bytes / 28 张工单（基线）与 31,049 bytes / 27 张工单（方案 C），`profit_amount_nullable=null`、`external_write_performed=false`、`profit_calculation_performed=false`。
- 异常三方案实测通过：紧急插单（未配置成本单价态显示物理量且无 `0.00 元`，确认锁定与导出成功）、产线降载 50%、全停模式、来料质检 `B-RM01-2606` 扣 600 kg（真实 base_uom 标签）；配置成本单价 120/15/8 后紧急插单三方案 `cost_rates_configured=true`，作业成本差 `A=372 / B=1780 / C=180 元` 且界面切换为真实金额口径。
- 配置中心实测通过：4 控制面域卡片、成本单价保存并自动生成/生效 `CONSTRAINTS_5M1E v2`、字典 `otif_rate` 30 天历史影响预览 200 且未勾选确认生效按钮禁用、规则库默认 SOFT 与 HARD 特例保留、冲突预检 200。

## 六、逐页截图核验结论（独立 Reviewer 自查，Before/After）

- **Before 基准**：`d4caec4` 截图存于 `docs/v2_ui_unification/screenshots/`（如 `01_cockpit_1440x900.png` 曾存在上下两套 KPI / 空壳旧区；`06_mps_1440x900.png` 为旧版聚合页；`23_decisions...` 含旧工具栏残留）。
- **After 交付**：`docs/v2_ui_unification_fix/screenshots/` 共 24 张（8 页 × 2 视口 + APS 负荷/四阶段/快照 3 张 + 决策简报/降载/质检/配置成本 4 张 + 决策配置后 1 张）。

逐页目视核验：

1. **01_cockpit（1440 / 1280）**：顶栏 7 项完整、`T_GD01 / FAC01` 完整无省略号；仅 1 排 4 卡 + 2 张真实图（趋势图柱线完整、右图 LN-01/02/03 负荷柱与瓶颈标签完整）；无上下两套指标卡、无空壳文案、无按钮重叠。
2. **02_demand（1440 / 1280）**：4 卡数字与真实 stage1 一致（1440 截图 `1400 箱 / 1475 箱 / 2740 箱 / 4 / 2`）；两张三口径图完整；明细表首屏露出 MTO 行与行内操作按钮，无遮挡；无空载占位与 Toast 残留。
3. **03_sop（1440 / 1280）**：4 卡（2740 箱 / 2490 箱 / 228.4 h / 57.21%）与供需平衡组合图完整，右轴工时折线清晰；表格右侧列（安全库存状态）完整显示，无横向截断。
4. **04_mps（1440 / 1280）**：顶部唯一一套 MTS/MTO 快切；周计划柱状图（2 周）与 84 行日计划表首屏正常；无旧表堆叠。
5. **05_aps（1440 / 1280）**：14 天×3 产线甘特图 28 张工单完整可见，1440 与 1280 下 SKU 编码均单行无折行，换型 chip 橙色区分清晰；`05_aps_load_1440x900.png` 展示 LN-02 负荷柱与摘要；`05_aps_stages_1440x900.png` 展示四阶段抽屉表格；`05_aps_snapshot_1440x900.png` 展示锁定快照号与可导出状态；无重叠/截断。
6. **06_inventory（1440 / 1280）**：4 卡（450 箱 / 2900 kg + 其他单位 / 0 批 + 653.39 / 75.00% 缺口 RM-01）；成品水位 vs 安全库存柱状图 + 原料批次表（kg 单位、AVAILABLE、效期）完整，无 Toast 遮挡、无空壳文案。
7. **07_decisions（1440 / 1280）**：旧工具栏已清除，仅 3 张异常入口卡；1440 首屏展示紧急插单 A/B/C 三方案卡、KPI 图、成本/物理量图（未配置提示）；`brief_1440` 展示四段式简报全文与确认/导出按钮；`derating` 展示 LN-02 降载三方案；`qc` 展示 RM-01 600 kg 质检扣减；`cost_configured` 展示 372/1780/180 元真实作业成本。1280 为干净入口态，无溢出与遮挡。
8. **08_config（1440 / 1280）**：左侧配置中心导航完整，版本化控制面 4 域卡片与历史版本表正常；`08_config_cost_configured` 展示 `CONSTRAINTS_5M1E v2 ACTIVE` 与“已配置成本单价”绿色状态；无决策 Toast 遮挡，无禁用词。

未发现重叠、控制台报错、空壳占位、截断或上下两张皮残留。

## 七、残余风险与说明

- 旧 v1 页面源文件仍保留在 `frontend/src/pages/` 中但已不被 `App.tsx` 路由引用，目的是满足 `frontend/tests/wave5a/5b` 等静态棘轮断言；后续如清理需同步更新历史测试基线。
- AI 部分按本次红线保持冻结，顶栏/业务页/隐藏侧栏均未露出 `AI 助手`、`AI 建议` 入口。
- 审计基于黄金单 scope `T_GD01/FAC01` 真实后端 + 本地 Doris；多账套切换 UI 已具备但当前库仅 1 个可用 scope。
- 1280 决策页截图记录的是干净入口态；三方案结果与成本区分度截图以 1440 为准（同一组件响应式布局，1280 无溢出断言通过）。
- 配置中心左侧仍保留旧管理员菜单项（如“工厂与主数据”等），属于 d4caec4 整合后的既有管理壳层，不含禁用词，不影响 7 步业务主线。
