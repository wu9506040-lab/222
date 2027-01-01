# SCM v2 P2 总自审与 VRT 视觉对比报告

- 日期：2027-01-01
- 分支 / 远端：`main` → `repo222`（`https://github.com/wu9506040-lab/222.git`），未配置 `origin`，未使用 `--no-verify`
- 结论：**P2-0 → P2-1 → P2-2 → P2-3 全部完成；后端 v2 单测、黄金校验、棘轮门禁、前端构建/测试与 After VRT 均通过。**
- 说明：P2-2 与 P2-3 共用 `App.tsx` 路由/导航与 `v2.css`，在同一前端检查点 `0abffa3` 合并提交，避免提交无路由引用的页面或引用未提交页面的中间态。

## 1. 子步与 commit 记录

| 子步 | commit | 范围与改动文件 | 验证结果 |
|---|---|---|---|
| P2-0 | `8c12623` | `backend/app/services/v2_experience_rules.py`、`backend/app/api/routers/v2_control_plane.py`：清除 `FAC01` / `CUST-A-02` 默认值，改为必填或 `None`；`backend/tests/test_v2_p2_0_defaults_guard.py`：源码扫描 + 行为防复发测试 | 守卫测试通过；v2 全量单测退出码 0 |
| P2-1 | `e98bdba` | 新增 `backend/app/services/v2_planning_service.py`、`backend/app/api/routers/v2_planning.py`、`backend/tests/test_v2_p2_1_planning_api.py`，注册进 `ALL_DOMAIN_ROUTERS`。接口挂载 `/api/v1/v2/planning/*`：`GET /context`、`POST /baseline`、`POST /mode-switch`、`POST /exception`、`POST /exception/export`；写路由强制 `require_roles(*ROLE_APS_WRITE)` + `trusted_actor_name`；三类异常复用 P1-4 确定性引擎输出 A/B/C 三方案、四段式白话简报与工单包 | 3 项接口测试通过；v2 全量 27 项测试退出码 0 |
| P2-1 补丁 | 随 `0abffa3` | `v2_planning.py` 的 `GET /context` 增加 `raw_items` / `raw_batches`，供前端质检批次下拉使用 | 上下文实测 `RAW_ITEMS=4 RAW_BATCHES=7` |
| P2-2 / P2-3 | `0abffa3` | 新增 `frontend/src/utils/v2Api.ts`、`frontend/src/pages/V2WorkbenchPage.tsx`、`frontend/src/pages/V2ConfigCenterPage.tsx`、`frontend/src/styles/v2.css`、`frontend/scripts/v2_vrt_after.mjs`、`backend/tests/v2_golden/seed_v2_platform.py`；修改 `frontend/src/App.tsx`（注册 `/v2`、`/v2/config`、导航入口、`v2-shell-mode`）、`frontend/src/main.tsx`（引入 `v2.css`）。新增 P2 VRT Before/After 截图与 `after_vrt_result.json` | 前端 `npm run build` 退出码 0；`npm test` 67/67；After VRT 53 项检查通过、13 张截图、console/page error 0 |

## 2. 红线与契约逐项核对

| 契约 / 红线 | 核对结果 |
|---|---|
| 读写分离：Doris 只读、PG 承接控制面/方案/工单包 | P2-1 `v2_planning_service` 写入仅落 PG 平台库表 `scm_baseline_work_orders` 与控制面版本；读上下文继续走 P1 `warehouse_client` 只读事实层，未写 Doris |
| MTS / MTO 一键快切 | `POST /v2/planning/mode-switch` 写控制面新版本；UI 分段按钮实测 MTS→MTO→MTS 切换后状态文案与预测权重联动，单测覆盖 MTO 版本号与 forecast_weight=0 |
| 三类异常 → A/B/C 三方案 + 四段式白话简报 | UI 异常入口覆盖紧急插单 / 产线停机缺人 / 来料质检不合格；实测 GS-03 紧急插单 `FG-MTS-01 / 120 / 2027-01-06 / SO-2611 / CUST-KA-01` 返回 A/B/C 三卡、推荐方案 C、四段式简报齐全 |
| 标准可执行工单包，不直写外部系统 | 底部一键导出返回 `work_orders` 非空（27 张）、文件名含方案标识；校验包内保留 `profit_amount_nullable: null` 槽位，一期不计算该指标 |
| 指标口径统一由配置中心维护 | 主屏所有指标悬停调用上下文中的 `cfg_business_dictionary` 生效版本；实测悬停 `otif_rate` 弹出“订单满足率”白话解释与字典版本 v1；主屏无常驻公式小字块、无手工甘特拖拽；旧全局导航壳在 `/v2*` 隐藏 |
| 控制面版本化 + effective_from | 配置中心 4 类摘要卡（产线/班次日历/5M1E 约束/计划模式）+ 版本表；新建版本保存 DRAFT，列表确认生效；`effective_from` 随版本写入 |
| 业务数据字典 30 天历史影响预览（GS-07） | 编辑 `otif_rate` 公式后试算 30 天：显示当前生效值 `0.9000` → 候选值 `0.8750`、变化 `-0.0250 / -2.50 pp`，按物料明细展示；勾选确认后“确认生效”才启用；公式编辑保存/生效链路已修正为仅一次带 query 的激活调用 |
| AI 经验规则默认 SOFT（ADR-04） | 规则卡展示 `EXP-GS06-R01`（HARD/DRAFT，标注“人工显式升格 HARD 特例”）与 `EXP-DEFAULT-SOFT-01`（SOFT/ACTIVE，优先级 40，冲突预检 PASSED/NO_CONFLICT）；实测冲突预检与 `EXP-GS06-R01` 一键确认生效为 ACTIVE |
| 黄金数据隔离 | 所有黄金夹具仍仅在 `backend/tests/v2_golden/` 与 `data/v2_golden/`；`seed_v2_platform.py` 是测试目录内的本地演示/VRT 种子工具，不接入生产启动链；`doris` 模式种子硬门禁未改动 |
| 静态类型棘轮 | 清理新前端文件中全部 `: any` / `as any` / `<any>` 后，`test_wave17_frontend_engineering_ratchet.py` 通过（`any` 命中 0，API 契约匹配通过） |
| 受限词与旧页面兼容 | 主屏与配置中心断言不含受限词；旧 `/` 与 `/config` 路由及旧页面代码保留，未删除旧 e2e 依赖 |

## 3. 自动化门禁实跑与原始输出

工作目录：`E:\p0_3_final_repo`；Python 环境：`E:\new\.venv\Scripts\python.exe`（完整项目 venv）。

### 3.1 v2 后端测试（P1 + P2）

命令：

```powershell
E:\new\.venv\Scripts\python.exe -m pytest --noconftest -p no:cacheprovider backend\tests\test_v2_p1_1_warehouse_and_seed_gate.py backend\tests\test_v2_p1_2_repository_cqrs.py backend\tests\test_v2_p1_3_control_plane_dictionary_rules.py backend\tests\test_v2_p1_4_golden_gs_reconciliation.py backend\tests\test_v2_p2_0_defaults_guard.py backend\tests\test_v2_p2_1_planning_api.py -q
```

原始输出：

```text
...........................                                              [100%]
V2_TESTS_EXIT=0
```

### 3.2 黄金套件校验与 GS-01..07 对账

```text
VERIFY_GOLDEN_KIT: PASS (checks=537, errors=0)
VERIFY_GOLDEN_EXIT=0

GS_RECONCILIATION: PASS scenarios=7 checks=57 passed=57 failed=0
GS_RECONCILER_EXIT=0
```

### 3.3 棘轮门禁

命令（`PYTHONPATH=E:\p0_3_final_repo\backend`）：

```powershell
python -m pytest --noconftest -p no:cacheprovider backend\tests\test_wave0_ratchets.py backend\tests\test_wave17_frontend_engineering_ratchet.py backend\tests\test_wave24_backend_service_size_ratchet.py backend\tests\test_wave35_no_silent_except_pass.py backend\tests\test_wave36_frontend_ssot_redlines.py backend\tests\test_wave58_phase1_p0_security_and_pg16_gate.py -q
```

原始输出：

```text
.......................                                                  [100%]
RATCHET_CLEAN_EXIT=0
```

说明：`test_wave66_cold_bootstrap_and_imports_gate.py` 仍有 1 项**P1 已披露的基线遗留失败**（`backend/app/db/cache.py:272` 导入不存在的 `get_current_tenant_id`，相关文件本 P2 未改动），不属于 P2 引入；未在本次强行修改无关基线模块。

### 3.4 前端类型检查、构建与测试

```text
npm run build  -> ... ✓ built in 9.94s ; BUILD_EXIT=0
npm test       -> # tests 67 / # pass 67 / # fail 0 ; FRONTEND_TEST_EXIT=0
```

（`npm run build` 已包含 `tsc --noEmit && vite build`。）

### 3.5 After VRT 自动回归（Playwright）

```powershell
$env:V2_VRT_BASE='http://127.0.0.1:8010'; node scripts\v2_vrt_after.mjs
```

原始末尾输出：

```text
[shot] functional-1440x900-rules-activated -> after_config_rules_activated_1440x900.png
VRT_AFTER_RESULT={"checks":53,"screenshots":13,"console_errors":0,"page_errors":0}
VRT_EXIT=0
```

## 4. VRT 视觉对比与 Reviewer 核验

截图目录：`docs/v2_p2/vrt/`；自动检查结果：`docs/v2_p2/vrt/after_vrt_result.json`（53 项 checks 全为 true）。

### 4.1 改动前（Before）是什么样

- `before_main_1440x900.png` / `before_main_1280x800.png`：旧根路径 `/` 的兼容壳页面，顶部为旧全局多页签导航与演示入口，内容密度高、指标口径靠静态展示，无 v2 计划模式快切与三类异常触发入口。
- `before_config_1440x900.png` / `before_config_1280x800.png`：旧 `/config` 大而全配置页，无 v2 版本化控制面摘要、无 30 天业务字典影响试算与 AI 经验规则默认 SOFT 闭环。
- 4 张 Before 图在修改前采集，console error 均为 0。

### 4.2 改动后（After）变成了什么样

| 截图 | 视口 | Reviewer 核验结论 |
|---|---|---|
| `after_main_1440x900.png` | 1440×900 | 极简顶栏（品牌 + 配置中心入口）、顶部 MTS/MTO 快切、异常触发入口、基线指标条、A/B/C 三方案对比卡完整可见；旧全局导航壳已隐藏；无遮挡、无横向溢出，console error 0 |
| `after_main_1280x800.png` | 1280×800 | 三方案卡片三列等宽排在视口内，无重叠、无截断；顶部与基线条正常换行/压缩；console error 0 |
| `after_main_brief_1440x900.png` / `after_main_brief_1280x800.png` | 1440×900 / 1280×800 | 滚动到四段式简报后“改动了什么 / 前后变化 / 造成什么影响 / 为什么这么改动”四块与底部“一键导出标准可执行工单包”栏完整可见，无文字截断 |
| `after_main_hover_1440x900.png` | 1440×900 | 悬停 `otif_rate` 的 `?` 触发器弹出业务数据字典提示“订单满足率 / 到期订单里按时且足量交出去的比例 / 字典版本 v1”，Popover 正常显示且未超出视口 |
| `after_config_1440x900.png` / `after_config_1280x800.png` | 1440×900 / 1280×800 | 配置中心顶栏、三段锚点导航、4 张控制面摘要卡（产线/班次日历/5M1E/计划模式）与版本表正常；小屏摘要卡自动两列排布，无截断/错位 |
| `after_config_dictionary_1440x900.png` / `after_config_dictionary_1280x800.png` | 1440×900 / 1280×800 | 业务数据字典六行版本（含 `otif_rate` v1 ACTIVE 与 v2 DRAFT 候选）、白话说明、公式列与“编辑公式”按钮完整可读，无横向溢出 |
| `after_config_rules_1440x900.png` / `after_config_rules_1280x800.png` | 1440×900 / 1280×800 | AI 经验规则库展示 `EXP-GS06-R01`（HARD / DRAFT，人工显式升格说明）与 `EXP-DEFAULT-SOFT-01`（SOFT / ACTIVE，权重 40，冲突预检 PASSED），按钮完整无重叠 |
| `after_config_dict_preview_1440x900.png` | 1440×900 | 字典预览弹窗完整落在视口内；显示当前值 0.9000、候选值 0.8750、变化 -0.0250 / -2.50 pp 及按物料明细；勾选确认后“确认生效”启用，无截断/错位 |
| `after_config_rules_activated_1440x900.png` | 1440×900 | 功能检查后规则区：`EXP-GS06-R01` 状态由 DRAFT 变为 ACTIVE，提示语与按钮状态正确，无 toast 遮挡、无错位 |

### 4.3 交互功能核验（After VRT 脚本内断言）

- 主屏触发紧急插单：经真实弹窗填写并提交，返回并渲染 A/B/C 三方案，推荐唯一（方案 C），四段式简报四块齐全。
- 导出：实际触发下载事件，文件名含方案标识且以 `.json` 结尾；JSON 含非空 `work_orders`（27 张），`profit_amount_nullable` 为 `null`。
- 模式快切：MTS→MTO→MTS 真实点击，状态分别切到“当前 MTO”与“当前 MTS”，控制面生成版本记录。
- 字典：`otif_rate` ACTIVE 行打开编辑弹窗 → 试算 30 天历史影响 → 断言 0.9000/0.8750/-0.0250/-2.50 pp → 勾选确认（脚本中取消关闭，不改写基础数据）。
- 规则：`EXP-DEFAULT-SOFT-01` 冲突预检 PASSED；`EXP-GS06-R01` 一键确认生效 DRAFT→ACTIVE 成功。

## 5. 对抗评审发现、假设与残余风险

1. **前端演示范围默认值（非 P2-0 清理范围，需披露）**：`frontend/src/utils/v2Api.ts` 的 `getV2Scope()` 在 URL 查询参数与 localStorage 均缺失时回退到黄金演示账套 `T_GD01` / `FAC01`，便于开箱演示；后端 P2-0 两文件已无该默认值。建议 P3 接入租户/工厂选择器或登录用户上下文，消除前端演示默认。
2. **本地演示种子脚本**：`backend/tests/v2_golden/seed_v2_platform.py` 仅用于本地黄金数据集演示与 VRT，位于测试目录内，不进入 `backend/app` 启动/种子链；`SCM_DATA_SOURCE=doris` 硬阻断老演示种子逻辑未修改。执行它会重建本地 `var/platform.db`（gitignored）中 `T_GD01` 平台数据；After VRT 的功能性写入（模式版本、规则生效）发生在干净截图之后。
3. **全量 pytest 基线债务**：P1 报告披露的 26 项历史基线失败仍在，未在 P2 范围内修复；本次 P2 新增/涉及测试与 6 组关键棘轮全部通过（含清理新前端 TS `any` 后的 wave17）。`test_wave66` 的旧 `cache.py` 导入问题是其中一项。
4. **归档版本按钮文案**：控制面版本表中 ARCHIVED 版本仍显示“确认生效”（等价于回滚激活），功能正常但文案可以更明确，建议后续统一为“回滚生效”。
5. **视口覆盖**：VRT 覆盖 1440×900 与 1280×800 桌面/笔记本视口；移动端未在本阶段要求内验证。
6. **运行环境备注**：本机 8000 端口存在旧进程遗留监听异常，VRT 实际使用 8010 端口起本地后端（`V2_VRT_BASE` 可覆盖），不影响代码与断言结果。

## 6. 推送记录与命令

仅推送 `repo222 main`，未推送 `origin`，未使用 `--no-verify`。

Windows `cmd.exe` 单行命令：

```bat
cd /d E:\p0_3_final_repo && git push repo222 main
```

本报告为独立 `docs(p2)` 提交，随 P2-2/P2-3 提交 `0abffa3` 一并推送到 `repo222 main`。
