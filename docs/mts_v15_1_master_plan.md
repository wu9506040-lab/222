# MTS 产销一体智能平台 · 内核改造方案（v14.21 → v15.1 定稿版）

> **副标题**：Plan Branch & Merge（全自动智能分支计算 + 人工确认合并 + 一本账白盒内核）
> **文档版本**：v15.1 · 2026-12-25（基于原 v15 草案完成架构评审、基线校正与渐进式信任机制升级）
> **唯一代码基线**：`main = 177fcee`（`v14.21`，仓库 `https://github.com/wu9506040-lab/222.git`）
> **适用对象**：后端 / 前端 / 算法 / 测试 / 产品 / AI 协同开发
> **执行铁律**：按 WP 顺序施工；每个 WP 必须通过对应 `pytest` + `npx tsc --noEmit` + `npm test` + `npm run build` + 真实浏览器截图门禁，方可进入下一包。

---

## 0. 一句话定位、核心范式与四条铁律

**产品定位**：过去，计划员、排产员、库管围着三张 Excel 互相拉公式做预测、排产、管库存；MTS v15.1 要做的是——**系统在独立「计划分支（Plan Branch）」里全自动把整本账算完，中间暂停摊开白盒对比账单与公式栏给人确认；确认过了就原子合并进主分支 `main`，人改了任意一格就自动 Fork 新分支续跑全部下游，始终是全自动智能、永远是一本账**。

### 核心交互范式：Git 式的「Plan Branch & Merge（计划分支合并）」

```mermaid
flowchart LR
  MAIN["主分支 main\n(全站唯一生效的一本账)"] --> AUTO["系统自动切出草稿分支\nbranch/auto-0630\n全自动跑完 5 步(绝不污染 main)"]
  AUTO --> GATE{"中间暂停 · 人工确认门禁\n看一本账 Diff + 4 要素白盒卡 + 公式栏"}
  GATE -- "① 确认通过 (Merge)" --> NEWMAIN["原子合并进 main\n新正式版本 + 清缓存 + 留审计 (随时 Revert)"]
  GATE -- "② 人修改了某项 (Fork)" --> REV["自动切出修订分支\nbranch/rev-2\n自动重算全部下游形成新一本账"]
  REV --> GATE
  GATE -. "③ 信任期满开启 Auto-Merge\n(小变动护栏内自动合并 + 可一键撤销)" .-> NEWMAIN
```

- **解开“既要全自动智能、又不能前期黑盒乱改正式库”的矛盾**：
  - **算（始终 100% 全自动、零中断）**：绝不是“预测等人点确认后排产才算，导致信息不全”。无论什么模式，系统定时（默认每日 `06:30`，**可配置**运行时间/频次）或事件触发时，都在独立草稿分支里**一口气把 5 步全链跑穿**（清洗/因子 → 预测 → 吃分支最新预测算安全库存/净需求/齐套 → 吃分支最新净需求与齐套跑 MPS/APS 有限排产），产出 1 份信息 100% 完整的一本账草稿，**只在全链终点暂停一次**。
  - **落（渐进式放权，解决“开会忘了点确认怎么办”——以下时间与阈值全部可配置）**：
    - **L1 · 分支确认态（`branch_confirm`，新客户冷启动默认）**：所有自动算完的分支暂停在终点合并门禁，到设定通知时间（默认 `08:30` 早报或立即推送，**可配置**免打扰时段）发送提醒；计划员花 3 分钟审一张「今日方案分支 Diff」→ **总共只点 1 次「确认合并」** 进 `main`，或微调任意一格自动 Fork 新分支后台一口气续跑全部下游；超时未处理（默认 `180` 分钟 / 如 `10:00`，**可配置**）自动标红催办升级主管，同时车间 `main`（尤其 D1–D3 冻结区）稳定运行不卡线。
    - **L1.5 · 超时静默自动合并（`timeout_auto_merge`，半托管过渡态）**：对**低风险常规分支**（护栏内、无交期恶化、加班成本在阈值内），算完按设定通知窗口提醒复核，**若在可配复核窗口（默认 `120` 分钟，支持仅按工作时段计时）内无人修改或驳回，到期自动合并进 `main`**（仍支持可配时长内一键 Revert，默认 `48h`）；高风险/冲突分支永远停在门禁等待显式确认，超时只升级催办主管、绝不自动合并。
    - **L2 · 护栏自动合并态（`exception_auto`，14 天采纳率 ≥ 90% 后由客户主动切换）**：满足分层护栏的小变动分支算完秒级（`auto_merge_delay_minutes = 0`）自动 Merge 进 `main` 并生成「昨夜自动执行回执（默认 `48h` 内可一键 Revert）」；越界/冲突分支依然暂停进例外队列。
    - **L3 · 分品类托管**：常规标品走 L2，高风险品（年货礼盒/新品/短保）永久走 L1。

### 四条设计铁律

| # | 铁律 | 含义（做什么 / 不做什么） |
|---|---|---|
| 铁律 1 | **一本工作簿（参数化同源）** | 全站同一指标走 `metrics_registry` 单一计算层，支持动态切工厂（`DG`/`FS`/`SZ`）、品类、日期与版本；不做“各页各写一套 SQL”。 |
| 铁律 2 | **双向传导 + 分支原子性** | 预测 ↔ 安全库存 ↔ 库存批次 ↔ 净需求 ↔ 齐套 ↔ APS 之间通过 `plan_branches` 双向重算；任何改动只在分支试算，Merge 才原子切换 `main` 并强制 `bump_write_version()` 清缓存。 |
| 铁律 3 | **白盒 4 要素回执 + 公式栏** | 每条自动/人工分支必须自带「触发信号 + 备选对比 + 6 项影响账单 + 干预/撤销口」；任意核心数字点击展开 `TraceDrawer` 确定性公式栏（LLM 只能在 trace 之上摘要，严禁另算数）。 |
| 铁律 4 | **收敛配置底座 + 零业务魔法数字 + 1-2-3 级一屏渐进配置** | 全部业务阈值、周期、权重、红线统一收敛至 `feature_registry` + `planning_policy` + `auto_plan_schedule / autonomy_policy / autonomy_rules`（严禁在业务代码写死魔法数字、严禁新建平行配置体系）；前端配置中心采用「1 级域导航 → 2 级摘要卡片 → 3 级滑出抽屉」一屏架构，绝不拥挤堆砌长表单。 |

**明确不做（防跑偏）**
1. 不改 `CockpitPage` 经营总览布局，不重做现有导航与信息架构；
2. 不做“每一步弹窗打断”的繁琐审批流（所有草稿在后台一次算完，统一在一个分支 Diff 里确认）；
3. 不新建独立的“AI 解释大屏”或“BI 大屏”；
4. 本期不做 ML 自学习调权（先把 `decision_outcomes` 采纳率与偏差事实攒齐，下一期迭代）。

---

## 1. 基线校正（v14.13 → v14.21 已完成项 vs 剩余真痛点）

> 原 v15 草案基于 `v14.13 (339cf6e)`；当前最新仓库已推进至 `v14.21 (177fcee)`。施工前必须分清哪些**已解决（严禁重复造轮子或覆盖）**，哪些**仍是真痛点**。

### 1.1 `v14.8 / v14.14 – v14.21` 已完成项（直接复用，禁止重做）

| 版本 / Commit | 已解决能力 | 对应文件 |
|---|---|---|
| `v14.8` | 跨进程写版本号只读缓存（`cached_read` / `bump_write_version`） | `backend/app/db/cache.py` |
| `v14.14–v14.17` | 经济调拨门禁、FVA 未来周采纳 AI 回滚、APS 甘特最大化与专注模式 | `sop.py`, `fva_audit.py`, `ApsPage.tsx` |
| `v14.18 (ecf9e9e)` | **止血**：`GET /weather/business-context` 严格只读不静默写库并留审计；修复 `consolidate_small_batches` 小单合批 500；修复总览齐套红绿灯 | `weather.py:1341`, `aps.py:4500`, `cockpit.py` |
| `v14.19 (49366bb)` | **口径收口**：统一 97.5% 齐套口径、`plan_versions` 严格按前 8 周算 `future_8w_qty`、渠道效期红线统一 `2/3 · 1/2 · 1/3` | `plan_versions.py:75`, `lot_lifecycle.py:139` |
| `v14.20 (13ce058)` | AI 助手防幻觉与基准日/齐套路由修正 | `agent/orchestrator.py`, `forecasting.py` |
| `v14.21 (177fcee)` | **统一特征与约束配置中心**（模具/冷库/技师池/齐套/CIP/冻结/商业事件 + 3 套行业模板） | `feature_registry.py`（617 行）, `FeatureRegistryPanel.tsx`, `ActiveFeaturesStrip.tsx` |

### 1.2 当前 `v14.21` 仍存在的 6 大核心真痛点（v15.1 攻坚目标）

1. **P-1 自治引擎沉睡**：`autonomy_and_docs.py` 的 `run_full_chain_auto_plan`（L781）已写好 5 步，但 `auto_plan_schedule.is_enabled = 0`，`frontend/src` 中搜 `auto-plan` / `clarifications` / `autonomy` 为 **0 入口**。
2. **P-2 缺少统一「计划分支（Plan Branch）」与双向传导**：目前 `sandbox_sessions`、`plan_versions`、`snapshots` 三套机制各自为政；改安全库存、改预测、刷天气没有统一的分支试算、6 项影响账单、原子 Merge 与统一 Revert；且缺少「6 周 Pre-build 后仍有净缺口 → 反推需求/加班/外协/晚交选项」的反向边。
3. **P-3 安全库存仍是手填，不是模型推导**：`safety_stock_schedules` 已有分时段存储能力，但数值不是由 `z(SL)·σ·√LT·k_event` + 保质期封顶自动推导，也没有逐 SKU-仓服务水平目标。
4. **P-4 保质期与 QMS 隔离未进入运行时决策**：9 种账面缺料未正确区分“在途可覆盖（`effective_gap=0`）”与“真缺料”；QMS 隔离 350 套仅拦 1 张 MO 而非全部受影响 MO（012/013/014/015）；存在开工日早于 `mat_eta` 的工单；原料 FEFO（先到期先消耗）与成品渠道效期约束未进排产评估。
5. **P-5 缺少确定性白盒「公式栏（TraceDrawer）」**：核心数字点击后看不到 `输入 → 因子/公式/约束 → 中间结果 → 上游源表` 的可重算追溯链。
6. **P-6 残余可信度与性能问题**：
   - 「旺季满载压测」直接修改正式库工单（应改为走 Plan Branch / 沙箱，显式 Merge 才生效）；
   - `App.tsx:111/602` 登录弹窗写死明文默认密码 `123456`，`RequireRole` 无权限时仅 toast 跳首页缺少清晰无权限提示页；
   - `AccountabilityCard.tsx` 加载中无骨架屏；`/aps` 与可执行计划表首屏偏慢；
   - `core/industry_packs.py` 中 `cap_execution_loop`、`cap_campaign_lot` 除定义文件外 0 引用，且与 `feature_registry.py` 存在双轨。

---

## 2. 解决方案（精简重构为 7 个工作包：WP-01 ~ WP-07）

> **通用开发规范**：
> - 所有新表/新列必须双写 `backend/app/db/schema.sql` 与 `schema_pg.sql`，并在 `migrations.py` 加幂等增量迁移；
> - 所有业务写库完成后**必须**调用 `backend.app.db.cache.bump_write_version(conn)` 刷新只读缓存，并写 `append_audit`；
> - 严禁破坏既有业务红线：企业名「东莞鼎峰食品有限公司」、三厂严格隔离（`DG`/`FS`/`SZ`）、全厂 12 小时工作制（`08:00–20:00`）、默认 `peak_prebuild_weeks = 6`、全站零毛利脏替换、老板视角中文大白话（`TermTip` 走 Portal）、前端 `: any` 保持 0。

---

### WP-01 残余可信度止血 + 参数化指标注册表（P0）

**目标**：先补齐演示/生产环境第一眼可信度缺口，同时建立参数化 `metrics_registry`（不破坏单工厂/品类/日期动态筛选）。

**改哪里 / 怎么改**
1. **残余 P0 止血**：
   - **旺季压测隔离**：`ApsPage.tsx` / `aps_load_profile` 切「旺季满载压测」不再直接覆盖正式 `work_orders`，改走沙箱/分支预览，显式点击「合并生效」才写正式库并支持一键回滚；
   - **认证与权限卫生**：[App.tsx](file:///e:/new/frontend/src/App.tsx#L111) 与 L602 移除默认预填密码 `123456` 与弹窗明文密码提示（仅 `PLATFORM_ENV=development` 下保留可选快捷演示角色按钮，生产态彻底隐藏）；`RequireRole` 无权限时展示清晰的「无访问权限」占位页（含当前角色、所需权限及返回按钮），不再静默重定向；
   - **骨架屏与性能**：[AccountabilityCard.tsx](file:///e:/new/frontend/src/components/AccountabilityCard.tsx) 增加 loading 骨架屏，后端 `/cockpit/accountability` 接入 `db/cache.py` 的 `cached_read`（目标 `< 1.0s`，P95 `< 1.5s`）；`/aps/overview` 与可执行计划表补齐索引与缓存（目标 `/aps < 3s`、计划表 `< 3s`）。
2. **参数化指标注册表 `backend/app/services/metrics_registry.py`**：
   - 收口 14 个核心指标：`demand_8w`、`demand_12w`、`net_gap`、`matrix_gap`、`fva_score`、`wape`、`bias`、`kitting_rate`、`effective_gap`、`dos_days`、`otd_14d`、`bottleneck_line`、`planned_output`、`revenue_forecast`。
   - **关键架构修正（对比原 v15）**：`compute(conn, code, *, factory="all", category="all", horizon_weeks=8, version_id=None)` **全部参数化 + 接入 `cached_read`**；`plan_versions.kpi_summary_json` 仅存全厂默认态版本快照用于 `/versions/diff` 历史对比，**绝不禁止动态工厂/日期实时过滤**。
   - 所有核心读接口响应统一附加 `meta: { version_id, branch_id, computed_at, trace_id }`。

**验收标准（DoD）**
- [ ] `backend/tests/test_ssot_cross_page.py`：4 个角色在 `factory=all / DG / FS / SZ` 下比对 6 个页面的 14 个核心指标，**同名指标差 = 0**；全部核心响应含非空 `meta.version_id` 与 `meta.trace_id`。
- [ ] 点击「旺季满载压测」后正式库 `work_orders` 数量与 `main` 版本不变；`AccountabilityCard` loading 有骨架屏且接口 P95 `< 1.5s`；登录弹窗无硬编码 `123456`；4 角色越权访问展示权限提示页。

---

### WP-02 Plan Branch & Merge 引擎（双向传导 + 统一回滚 + 并发锁）（P0 核心）

**目标**：把分散的 `sandbox_sessions`、`plan_versions`、`snapshots` 和原草案的 `change_requests` 统一收口为「计划分支（Plan Branch）」引擎；任何改动都在分支内自动重算整本账，确认 Merge 才原子切 `main`，修改自动 Fork 新分支续跑。

**改哪里 / 怎么改**
1. **新表 `plan_branches`（兼任 `change_requests` 账本）**：
   ```sql
   CREATE TABLE IF NOT EXISTS plan_branches (
     branch_id TEXT PRIMARY KEY,
     parent_branch_id TEXT,                 -- Fork 来源分支（主分支起则为 'main'）
     base_version_id TEXT NOT NULL,         -- 切出时的 main 版本号（用于乐观锁校验）
     kind TEXT NOT NULL,                    -- auto_full_plan | forecast_adjust | safety_stock_change | event_upsert | capacity_change | shelf_life_action | manual_override
     source TEXT NOT NULL,                  -- scheduler | planner | weather | expiry | api
     status TEXT NOT NULL,                  -- computing | awaiting_confirm | auto_merged | merged | forked | rejected | reverted
     owner_role TEXT NOT NULL DEFAULT 'planner',
     title TEXT NOT NULL,
     trigger_reason TEXT NOT NULL DEFAULT '',
     payload_json TEXT NOT NULL DEFAULT '{}',
     options_json TEXT NOT NULL DEFAULT '[]',     -- 备选方案对比（方案A/B/C 及代价）
     chosen_option TEXT DEFAULT '',
     impact_json TEXT NOT NULL DEFAULT '{}',      -- 6 项影响账单
     diff_summary_json TEXT NOT NULL DEFAULT '{}',
     snapshot_id TEXT DEFAULT '',                 -- 统一指向 snapshots 表（支持一键 Revert）
     merged_version_id TEXT DEFAULT '',
     actor TEXT NOT NULL DEFAULT '',
     trace_id TEXT NOT NULL DEFAULT '',
     notify_at TEXT DEFAULT '',                   -- 计划通知时间（考虑定时窗口与免打扰时段）
     notified_at TEXT DEFAULT '',                 -- 实际已通知时间（防重复推送）
     auto_merge_at TEXT DEFAULT '',               -- 超时自动合并时间（高风险/冲突分支留空，永不超时自动合并）
     escalate_at TEXT DEFAULT '',                 -- 超时升级催办时间
     escalated_at TEXT DEFAULT '',                -- 实际已催办升级时间
     created_at TEXT NOT NULL,
     merged_at TEXT DEFAULT ''
   );
   ```
2. **新建 `backend/app/services/plan_branch.py`（核心生命周期 API）**：
   - `create_and_compute(conn, kind, payload, *, parent_branch_id="main", source, actor, precision="fast")`:
     - **双档计算（关键架构修正）**：
       - `precision="fast"`（前端交互试算/微调，**目标 `< 500ms`**）：只增量重算受影响的 SKU 与对应产线的安全库存/净需求/齐套/粗负荷，不跑 12 线全量 CP-SAT；
       - `precision="full"`（每日 06:30 自动分支 / 最终确认 Merge 前精算）：跑完整 5 步全链（含 OR-Tools CP-SAT），产出精确的 6 项 `impact_json`：
         `{ service(otd/shortage_delta), inventory(value/dos_delta), waste(risk_qty/amount), cost(overtime/expedite_delta), demand(total/pct), schedule(orders/overflow_delta) }`。
   - `fork_branch(conn, branch_id, patch_payload, actor)`:
     - 人在待确认分支上改了任意参数/工单 → 原分支标 `forked`，自动切出 `parent_branch_id = branch_id` 的新修订分支，**自动续跑全部下游链条**并生成新的一本账 Diff，再次停在 `awaiting_confirm`。
   - `merge_branch(conn, branch_id, *, expected_base_version_id, actor, auto=False)`:
     - **乐观锁 + 单飞互斥锁（SQLite WAL 防撞库）**：检查 `expected_base_version_id == current_main_version_id`（防止 06:30 自动任务与前台并发写覆盖，不匹配返回 `409 Conflict` 提示“主分支已更新，点击自动 Rebase 重算”）；
     - 事务内：**统一打快照**（复写/扩展 `snapshots.py`，废弃平行回滚指针）→ 原子写业务表 → 发布新 `plan_versions` 并原子切 `is_active = 1` → **强制 `bump_write_version(conn)`** → `append_audit` → 标记 `merged` / `auto_merged`。
   - `revert_branch(conn, branch_id, actor)`:
     - 通过统一 `snapshot_id` 一键无损还原上一 `main` 版本，同时 `bump_write_version(conn)`。
3. **6 条双向依赖边与触发防抖（全部可配置，零魔法数字）**：
   - 预测 → 安全库存 → 净需求 → 齐套/MPS → APS 排产 → 回写库存投影；
   - **反向边（产能 → 共识需求）**：仅针对 **可配置提前备库窗口（`peak_prebuild_weeks`，默认 6 周）消化完之后仍剩余的净缺口**，且缺口 ≥ 可配触发门槛（默认 `50` 箱）时，才自动生成带成本代价的备选方案写入分支 `options_json`，绝不把已被 Pre-build 解决的峰值误报成异常。
   - **触发防抖与治理参数（落入 `planning_policy`）**：
     - **变动死区（Deadband）**：预测变动 `< X%`（默认 `1%`）或安全库存变动 `< N` 箱（默认 `20` 箱）不新建噪音分支；
     - **反向产能选项可配**：`加班 / 外协 / 跨线调拨 / 压需求或晚交` 逐项可配置启用开关、单位成本系数与推荐优先级顺序；
     - **分支保留与自动归档**：已合并/驳回的历史分支保留天数（默认 `90` 天）后自动归档清理。
4. **三大高频写入口接入分支**：
   - `POST /weather/refresh` → `create_and_compute(kind="event_upsert", source="weather")`；
   - `PUT /sop/safety-stock` & `/bulk` → `create_and_compute(kind="safety_stock_change")`；
   - 需求预测发布 / APS 重大重排 → 走 `merge_branch` 统一发版与清缓存。
5. **前端新组件 `PlanBranchDiffModal.tsx`**：
   - 统一渲染 **4 要素白盒回执卡**（触发信号 / 方案 A·B·C 对比 / 6 项影响账单 / 按钮组：`[✓ 确认合并进主分支]`、`[✎ 修改参数并自动重算新分支]`、`[✕ 驳回并记录原因]`）。

**验收标准（DoD）**
- [ ] `backend/tests/test_plan_branch.py`：提交天气刷新 / 安全库存调整 / 预测 +20% 均生成 `plan_branches` 记录且未 Merge 前 `main` 业务表 0 变更。
- [ ] 对待确认分支调用 `fork_branch` 修改 1 个安全线 → 自动生成子分支且下游净需求/齐套/负荷自动重算；`merge_branch` 后全站版本同步切换、`db_write_version` 递增、`revert_branch` 后逐字段还原。
- [ ] 并发乐观锁测试：两笔基于同一 `base_version_id` 的 Merge，第 1 笔 200 成功，第 2 笔返回 `409 Conflict`（零脏覆盖、零双 active）。
- [ ] 性能测试：`precision="fast"` 增量试算 P95 `< 800ms`。

---

### WP-03 自治引擎上电 + 全可配置调度/通知/超时自动合并中心（L1 分支确认 → L2 护栏自动合并）（P0/P1）

**目标**：给沉睡的 `autonomy_and_docs.py` 通电，默认以 **L1 人工确认分支** 跑通每日全自动智能，并将「**什么时候自动跑、什么时候自动通知/催办、多久无人处理自动合并**」全部做成可视化可配置规则，再用「14 天采纳率信任条」引导客户平滑开启 **L2 护栏自动合并**。

**改哪里 / 怎么改**
1. **默认上电与三组全可配置策略（扩展现有 `auto_plan_schedule`、`autonomy_policy`、`autonomy_rules`）**：
   - 所有新增字段同步双写 `backend/app/db/schema.sql` / `schema_pg.sql` 与 `migrations.py`；通过现有 `GET/PUT /api/v1/auto-plan/schedule` 与 `GET/PUT /api/v1/autonomy/policy` 读写，**每次变更强制写审计日志（`append_audit`）并立即重算 `next_run_at` 与待处理分支的定时字段**。
   - **① 自动运行时间配置（`auto_plan_schedule`）**：
     - `is_enabled`：新库默认 `1`（开启）；
     - `cadence`：`daily | weekdays | weekly | interval_hours`（默认 `daily`）；
     - `run_time`：主运行时间（默认 `06:30`），预留 `run_times_json` 支持每日多时段触发（如 `["06:30","13:30"]`）；
     - `run_weekdays_json`：运行工作日（如 `[1,2,3,4,5]`）；
     - `timezone`：时区（默认 `Asia/Shanghai`）；
     - `factory`：运行范围（`all | DG | FS | SZ`）。
   - **② 自动通知与催办配置（`auto_plan_schedule` / `autonomy_policy`）**：
     - `notify_mode`：`scheduled_window`（默认定时窗口汇总通知）或 `immediate`（跑完立刻推送）；
     - `notify_time`：定时通知时间（默认 `08:30`，避免 `06:30` 跑完就打扰员工）；
     - `quiet_hours_start` / `quiet_hours_end`：免打扰时段（默认 `22:00`–`08:00`，落在免打扰时段内的通知顺延至结束时刻统一发送）；
     - `notify_channels_json`：通知渠道（如 `["in_app","webhook","email"]`，复用现有通知中心与 `connectors` Outbox）；
     - `remind_before_auto_merge_minutes`：自动合并前二次预警提前量（默认 `30` 分钟）；
     - `escalate_after_minutes` & `escalate_target_role`：超时升级催办阈值（默认 `180` 分钟）与升级接收角色（默认 `管理层`）。
   - **③ 超时无人处理自动合并配置（`autonomy_policy` + `autonomy_rules`）**：
     - `autonomy_mode`（4 档）：
       - `branch_confirm`（**L1 默认**）：全链一口气跑完 5 步产出 `plan_branches(status='awaiting_confirm')`，只在终点等待 1 次确认 Merge；逾期未审按 `escalate_after_minutes` 自动标红催办升级主管；
       - `timeout_auto_merge`（**L1.5 半托管**）：仅针对满足 `autonomy_rules` 护栏的低风险常规分支，按 `notify_mode/notify_time` 通知复核，若在 `auto_merge_delay_minutes` 内无人驳回/Fork/暂停，到期自动执行 `merge_branch(auto=True)` 并保留可配时长一键 Revert；高风险/冲突分支**永远停在门禁等待显式确认，仅升级催办、绝不自动合并**；
       - `exception_auto`（**L2 进阶**）：满足 `autonomy_rules` 护栏则秒级（`auto_merge_delay_minutes = 0`）自动 `merge_branch(auto=True)` 并留可撤销回执，越界仍停在 `awaiting_confirm`；
       - `strict`：所有步骤拆单逐项人工确认。
     - `auto_merge_delay_minutes`：超时自动合并宽限期（可配分钟/小时，默认 `120`；L2 秒合时为 `0`）；
     - `auto_merge_clock_mode`：`work_hours_only`（**默认推荐**，配合 `auto_merge_work_start = '08:30'`、`auto_merge_work_end = '18:00'`，防止半夜/周末静默自动合并造成次日早班意外）或 `wall_clock`（自然时间连续倒计时）；
     - `auto_merge_risk_ceiling`：自动合并风险上限（默认 `low_only` **硬安全锁**——高风险/冲突分支的 `auto_merge_at` 强制置空，绝不因无人处理而自动合并）；
     - `revert_window_hours`：自动合并后一键无损撤销窗口（默认 `48` 小时）。
   - **后台调度器接线**：复用现有 [main.py](file:///e:/new/backend/app/main.py) 的 `_auto_plan_scheduler_loop`（60 秒 tick + `acquire_distributed_lock`），新增 3 个幂等扫描器：
     - `process_due_branch_notifications(conn)`（含首次通知与自动合并前 `remind_before_auto_merge_minutes` 预警）；
     - `process_due_branch_auto_merges(conn)`（严格二次校验风险等级与 `expected_base_version_id` 乐观锁）；
     - `process_due_branch_escalations(conn)`（逾期升级催办并写入站内通知/Outbox）。
   - `run_full_chain_auto_plan`（L781）改造为在 `plan_branches` 分支内执行，写 `auto_plan_runs`（增列 `branch_id`、`impact_json`、`merged_version_id`）及 `ai_clarifications`（增列 `branch_id`、`impact_json`、`auto_option`）。
2. **分层护栏表 `autonomy_rules` 与风控熔断（零硬编码）**：
   - 字段：`decision_type (demand_publish|mps_generate|aps_approve|safety_stock_apply|event_apply|expiry_action)`, `max_demand_delta_pct`, `max_ot_cost_increase`, `max_inventory_value_delta`, `max_waste_cost_delta`, `owner_role`, `delegate_role_or_user`, `enabled`；
   - **单日自动合并熔断器**：`max_auto_merges_per_day`（默认 `3` 次），超过上限当日强制转人工确认，防止上游异常数据导致连环误合；
   - **L3 托管规则矩阵**：支持按 `factory / category / abc_class / shelf_life_days <= X / is_new_sku` 细粒度指定各自走 `L1 / L1.5 / L2`；
   - **审批角色映射与休假代理转交**：各类决策的默认审批人（`owner_role`）、升级对象及休假代理人全部可配。
3. **信任与结果闭环表 `decision_outcomes`**：
   - 每次 Merge / Fork / Reject 自动落库（记录 AI 推荐选项 vs 人工最终选择 + 原因 + 沉淀的 KB 规则 ID）；
   - 计算「近 N 天直接采纳率」：统计窗口（默认 `14` 天）、最少样本数（默认 `10` 条）、推荐升级采纳率阈值（默认 `90%`）均在 `autonomy_policy` 可配；达标时前端提示“建议将小幅度常规变动升级为 L2 护栏自动合并”。
4. **前端最小增量入口（不动总览布局）**：
   - `App.tsx` 顶栏（通知/天气旁）新增徽标：**`待确认 M`**（严格按 `owner_role == 当前角色` 过滤，点击跳转 `/decisions`）；
   - `DecisionCenterPage.tsx`（`/decisions`）顶部新增 3 个紧凑区块：
     1) **今日自动方案分支（待合并 M）**：4 要素白盒卡 + `[✓ 确认合并]` / `[✎ 微调重算]` / `[✕ 驳回]`；低风险待合并分支若启用 L1.5，额外展示实时倒计时标签 **`距自动合并剩余 HH:MM · [暂停自动合并]`**（支持单分支临时暂停，避免正在开会讨论时误合）；
     2) **最近自动运行账单 & 信任度**：展示每日自动运行 5 步耗时、影响金额、L1.5/L2 已自动合并项的 **`[↺ 一键撤销]`** 按钮、当前模式切换（L1/L1.5/L2）与 14 天采纳率；
     3) **历史闭环复盘**：已生效决策的「结果评价（符合预期/偏差/错误）」打标。
   - 新增「**自动调度、通知与超时合并设置**」配置面板（挂在 `/decisions` 设置抽屉与 `/config` 中心），可一站式配置自动运行时间/频次、通知时间/免打扰/渠道、合并前预警、催办升级、超时自动合并时长/工作时段计时模式、风险上限与撤销窗口。

**验收标准（DoD）**
- [ ] 新库启动 `GET /auto-plan/schedule` → `is_enabled=1`；`POST /auto-plan/run` 在 L1 下产出 1 条 `awaiting_confirm` 分支且不改 `main`；前端点击「确认合并」→ 原子生效并写入 `decision_outcomes` 与 KB。
- [ ] 切至 L2（`exception_auto`）：护栏内自动 `auto_merged` 且 48h 内可一键 `Revert`；超阈值（如预测 +20%）自动暂停并出现在顶栏 `待确认 M`（按角色隔离验证：admin / planner / scheduler / data_mgr）。
- [ ] 运行时间、通知时间/免打扰时段、超时自动合并宽限期与计时模式（`work_hours_only`）均可通过 API/UI 实时修改并立即重算 `next_run_at` 与待审分支定时字段；免打扰时段内通知自动顺延至结束时刻；低风险分支支持单条「暂停自动合并」；**高风险/冲突分支即使超过宽限期也绝不自动合并，仅触发升级催办**。

---

### WP-04 模型推导分时段安全库存引擎（P1）

**目标**：安全库存由数学模型按 SKU-仓-周推导，自动随节日/误差动态升降、受短保红线封顶，变更走 WP-02 `plan_branches`。

**改哪里 / 怎么改**
1. 新建 `backend/app/services/safety_stock_engine.py`：
   - 核心公式：

$$
\text{SS}(s, w, t) = \min\Big(\, z(\text{SL}_{s,w}) \cdot \sigma_{\text{err}}(s, t) \cdot \sqrt{\text{LT}_{\text{weeks}}} \cdot k_{\text{event}}(s, t),\; \max(0, \text{可售寿命} - \text{LT}_{\text{days}} - \text{缓冲天数}) \cdot \bar{d}_{s,w} \,\Big)
$$

   - **模型全参数可配置（落入 `planning_policy`，零魔法数字）**：
     - 服务水平目标 `SL`：ABC 划分比例及 `A/B/C` 默认目标（默认 `95% / 90% / 85%`），支持按渠道或单品覆写；
     - 误差 $\sigma_{\text{err}}$：取 `fva_audit` / 回测真实误差标准差（无回测取品类均值），回溯窗口（`8 / 12 / 26` 周）与是否自动剔除断货周/大促异常周均可配；
     - $k_{\text{event}}$ 读取 `event_calendar`（WP-07）：节前自动抬升、节后自动回落至 `1.0`（提前/滞后周数与系数可配）；
     - 保质期封顶缓冲天数、手工覆写默认有效期（如 `14 / 30` 天或长期）及到期前提醒天数可配；
     - 重算死区（Deadband）：变动 `< ±5%` 且 `< ±20` 箱时不生成新分支；
   - 写入 `safety_stock_schedules`（增列 `source TEXT DEFAULT 'model'`、`calc_json TEXT`、`expires_at TEXT`）。
2. 与自动计划集成：每日自动分支第 2.5 步调用 `recompute_all()`，差异打包进分支，绝不绕过 WP-02 直写。
3. 人工覆盖：`PUT /sop/safety-stock` 写 `source='manual'` + 可选 `expires_at`（到期自动回落 `model` 推导值）。
4. 前端：`/sop`、`/inventory` 安全库存旁加 `模型`/`手工` 小标，点击弹出 `TraceDrawer` 查看 `{z, σ, LT, k_event, shelf_cap}` 分解。

**验收标准（DoD）**
- [ ] 注入春节事件重算：节前 4 周安全库存中位数较平周抬升 `≥ 20%`，节后 2 周自动回落；短保 SKU（保质期 ≤14 天）严格 `≤ 保质期封顶` 且非负；`source=model` 占比 `≥ 90%` 且 `calc_json` 重算误差 `≤ 0.1 箱`。
- [ ] 手工覆盖设 `expires_at` 过期后自动恢复为 `model` 值。

---

### WP-05 运行时批次保质期、原料 FEFO 与真实齐套约束（P1）

**目标**：让保质期与 QMS 隔离从“只看”变成“真算”；消灭 9 种假缺料与 14 张 ETA 冲突；避免 APS 硬约束引发求解崩溃。

**改哪里 / 怎么改**
1. **新建唯一权威可用库存服务 `backend/app/services/inventory_truth.py`**：
   - `get_usable_inventory(conn, item_id, item_type, warehouse_code, as_of, horizon_weeks)`：
     - 剔除 QMS 隔离批次与过期批次；
     - **成品**：按 `channel_shelf_life_rules`（唯一真相表）过滤满足渠道效期红线的批次；
     - **原料（FEFO 先到期先消耗）**：按剩余保质期升序分配批次，优先消耗近效期原料降低报废；
     - **在途**：仅当 `eta ≤ 开工日/需求周 − 缓冲` 时计入 `valid_in_transit`。
2. **统一齐套与净需求（单一函数 `evaluate_wo_kitting`）**：
   - `effective_gap = max(0, 需求 − usable_onhand − valid_in_transit)`；被在途足量覆盖的标 `status='在途覆盖'` 且 `effective_gap=0`（消除 9 种假缺料）；
   - QMS 隔离 350 套涉及的 4 张 MO（012/013/014/015）全部准确拦截或标风险；
   - 开工日早于 `mat_eta` 的工单自动标 `缺料/待到货` 或延后至 ETA 之后（`开工日 < 缺料ETA` 的已排产齐套单 = 0，豁免须填 `waived_reason`）。
3. **APS 效期软约束 + 降级转分支选项（关键架构修正）**：
   - CP-SAT 求解器内以**高惩罚软约束**引导排程满足 `完工后剩余寿命 ≥ 渠道红线`，**绝不写死硬约束导致 `INFEASIBLE` 崩溃**；
   - 排程完成后对仍存在 `shelf_life_risk` 的工单打角标，自动生成 3 个分支选项（`切低门槛渠道` / `减量分批` / `改期`）进 WP-02/03 确认队列。
4. **临期批次闭环与全参数可配（落入 `channel_shelf_life_rules` / `planning_policy` / `feature_registry`）**：
   - `remaining_days ≤ 阈值` 时生成带 `waste_risk_amount` 的处置分支（默认优先级 `调拨有需求仓 > 促销清仓 > 停补产`）；
   - **全部阈值数据化，严禁写死**：
     - **渠道效期红线表**：可视化增删渠道（商超/电商/特通/出口，默认 `2/3 · 1/2 · 1/3`）并支持按品类特例覆写；
     - **在途质检缓冲天数**：按物料类型（常温默认 `1` 天 / 冷链或需 QMS 抽检默认 `2–3` 天）配置 `eta` 到可领料缓冲；
     - **临期多级预警阈值**：黄牌/红牌剩余天数或剩余比例阈值及处置动作优先级顺序；
     - **替代料与豁免权限**：BOM 缺料时是否自动启用替代料开关，及缺料强行开工豁免的角色权限；
     - **APS 工艺与成本参数**：同工艺轻换线时长（默认 `15` 分钟）/深度 CIP 时长、小单合批上下限与 MOQ、分时电价（TOU）峰谷平电价与时段、效期软约束惩罚权重。

**验收标准（DoD）**
- [ ] 种子库重算：在途覆盖项 `effective_gap == 0` 且 `status == '在途覆盖'`；QMS 隔离 4 张 MO 全拦；全库 `开工日 < 缺料ETA` 的齐套已排产工单数 `= 0`。
- [ ] 构造短保超红线工单：APS 求解器稳定有解不崩，准确标记 `shelf_life_risk` 并生成带 3 选项的待确认分支；原料领料清单按到期日升序执行 FEFO。

---

### WP-06 白盒计算链：全局「公式栏（TraceDrawer）」（P1）

**目标**：让老板和计划员随便点一个核心数字，3 秒内看到确定性计算链路，彻底打破黑盒怀疑。

**改哪里 / 怎么改**
1. **新建 `backend/app/services/calc_trace.py`**（基于 `tracing.py` 扩展）：
   - 统一 `TraceNode` 结构：`{ node_type, node_id, label, value, unit, version_id, computed_at, inputs[], formula, factors[], constraints[{name, limit, used, binding}], steps[], revision{branch_id, actor, changed_at, rule_id} }`；
   - 注册 8 类构造器：`demand_week`、`forecast_factor`、`safety_stock`、`net_requirement`、`kitting`、`net_gap`、`capacity_bottleneck`、`wo_schedule`；
   - 新增 `GET /api/v1/trace?ref=node_type:node_id:version_id`。
2. **前端全局挂载 `TraceDrawer.tsx` + `TraceNumber.tsx`**：
   - 在 `App.tsx` 布局层挂 1 个右侧 480px 抽屉（Esc 关闭），包裹 `/`、`/demand`、`/sop`、`/inventory`、`/aps`、`/mps` 核心指标；
   - 抽屉展示：版本 chip、公式、输入源表、因子贡献条、命中约束（`binding` 高亮）、可点击的上游节点面包屑、底部 `[以此输入试算新分支]` 按钮（调用 WP-02 `precision="fast"`）。
3. **AI 助手约束与按角色脱敏配置**：
   - `agent/orchestrator.py` 输出的任何指标必须引用 `metrics_registry` 或带 `trace_ref`，只做文字摘要，禁止二次估算；查不到时明确回答“查不到”；
   - **可配置权限边界（`planning_policy` / `feature_registry`）**：支持按角色配置字段脱敏（如车间排程员仅看箱数/工时，管理层/财务看金额与资金占用）、是否允许 AI 主动发起草稿分支（仅试算不合并）、以及默认展示单位（万箱/万元）。

**验收标准（DoD）**
- [ ] `backend/tests/test_calc_trace.py` 覆盖 8 类节点，每类 `trace.value` 与页面同源 API 数值差 `≤ 0.01`；`safety_stock` 与 `demand_week` 公式重算闭合；`wo_schedule` 含产能/换线/加班/保质期约束且准确标出 `binding`。
- [ ] Playwright E2E：5 个主页面各点 1 个 `TraceNumber`，3 秒内弹出抽屉并可沿上游继续钻取。

---

### WP-07 配置即数据：扩展现有 `feature_registry.py` + 一屏 1-2-3 级渐进配置中心（P1/P2）

**目标**：把加因子、加事件、调约束、切行业包彻底收敛到 `v14.21` 刚建好的 [feature_registry.py](file:///e:/new/backend/app/services/feature_registry.py) 与现有核心配置底座中，消灭业务魔法数字和配置多头管理，并用**一屏 1-2-3 级渐进 UI** 保证清爽美观不拥挤。

**改哪里 / 怎么改**
1. **以 `feature_registry.py` 为唯一配置注册表（严禁新建平行 `config_registry`）**：
   - 扩展每条注册项携带 `scope (L1_platform|L2_industry|L3_tenant)`、`visibility (common|advanced)` 与 `applies_to_nodes[]`（前端每项旁展示 ⓘ「影响哪些计算节点」）；
   - 将 `aps_constraints` / `aps_calendar` / `planning_policy` 中的**基础作业与备库红线**全部收敛为统一渲染的 `effective_constraints`（APS 求解器与可执行计划表只读这一份，消灭“配置与计划表班次/换线打架”）：
     - **班次与工作制度**：按厂/产线配起止时间（默认 `08:00–20:00` 12h）、每周开工天数、单日加班上限；
     - **提前备库窗口（`peak_prebuild_weeks`）**：支持按**工厂/品类**差异化配置（如短保 `1–2` 周，礼盒耐储 `6–8` 周）；
     - **排产冻结区**：冻结天数（默认 `D1–D3`）及解锁冻结区权限角色；
     - **天气信号触发门槛**：温差 `±X°C` 或预警等级阈值才触发自动 `event_upsert` 分支。
2. **零魔法数字三底座统一收敛（不建散乱新表）**：
   1) `auto_plan_schedule` + `autonomy_policy` + `autonomy_rules`（自治、调度、通知、超时合并、熔断器、L3 托管矩阵、信任门槛、代理转交）
   2) `planning_policy` + `channel_shelf_life_rules`（备库窗口、安全库存 `SL`/回溯/死区、渠道效期红线、在途质检缓冲、临期预警、脱敏与 AI 边界）
   3) `feature_registry` + `event_calendar`（特征、约束、换线/CIP/TOU/惩罚权重、冻结区、天气与因子回测门槛、企业自有事件）
3. **新增 `event_calendar` 事件日历表（接入 `feature_registry` 的 `demand_feature`）**：
   - 预置食品饮料行业 7 大节点：春节、中秋、端午、618、双 11、元旦、国庆（含 `uplift_pct`、`dip_pct`、`lead_weeks`、`tail_weeks`）；
   - 支持企业自由增删自有活动（经销商订货会、周年庆、开学季等），同时驱动预测基线与 WP-04 安全库存的 $k_{\text{event}}$；天气事件通过 `event_upsert` 分支注入。
4. **4 步可视化「加一个因子」工作台（回测门槛可配）**：
   - 基于现有 `/factors/studio/*`（`routers/cleaning_factors.py`）补齐 4 步向导：① 定义数据源/方向/权重 → ② 绑定作用节点 → ③ 影子回测对比 WAPE 变化（WAPE 最低改善门槛 `≥ X%` 与回测窗口 `N` 周可配，达标才标「推荐发布」）→ ④ 发布进下一版本预测分支（全程不改代码不重启）。
5. **行业包实心化 & 清理僵尸开关**：
   - 为 `core/industry_packs.py` 3 套行业包补齐「对象 / 工艺模板 / 约束模板 / 事件模板 / 报表集 / 角色模板」六段实体配置（实现新客户开箱零配置直接可用）；
   - 对当前后端 0 引用的 `cap_execution_loop`、`cap_campaign_lot` 要么接通真实消费逻辑，要么标 `experimental` 并从配置界面隐藏。
6. **前端「一屏 1-2-3 级」渐进式配置中心设计（`1440×900` 一屏看完、绝不拥挤）**：
   - **第 1 级 · 左侧极简 5 域导航**（固定一屏高度，不滚屏）：
     1) `自治与调度`（运行时间、通知/免打扰、超时自动合并、熔断器、L3 托管矩阵、代理转交）
     2) `产销与库存策略`（`peak_prebuild_weeks`、ABC/SL 安全库存、Deadband 死区、反向产能选项、分支归档）
     3) `保质期与齐套红线`（渠道效期红线表、在途质检缓冲、临期多级预警与处置优先级、替代料与豁免权限）
     4) `工厂与排产约束`（班次与加班上限、冻结区、换线/CIP、MOQ 合批、TOU 电价、效期软惩罚权重）
     5) `事件、因子与权限`（7 大节日与自有事件、天气触发门槛、4 步加因子与回测线、字段脱敏、AI 助手边界）
   - **第 2 级 · 右侧一屏 2×3 摘要卡片网格**：
     - 顶部精简工具条：`行业包默认徽标` + `常用 / 全部` 视图切换 + `[恢复行业默认]`；
     - 每张卡片仅展示 **「标题 + 1 行当前生效摘要值 + 核心开关/快捷值 + `精调 →`」**，严格控制在 `1440×900` 单屏内完整呈现，留白舒适、零长表单拥挤。
   - **第 3 级 · 右侧 520px 滑出抽屉精调（点击第 2 级卡片展开）**：
     - 内部分为 **「常用参数」**（默认展开）与 **「高级策略」**（默认折叠：Deadband、熔断器、误差回溯窗口、在途质检缓冲、惩罚权重、脱敏与信任升级门槛等）；
     - 抽屉底部固定显示 `applies_to_nodes[]` 影响计算节点链路 + `[试算分支影响]` / `[保存生效]`（自动写审计与 `bump_write_version()`）。

**验收标准（DoD）**
- [ ] 前端 4 步新增一个外部因子并发布 → 下一次预测分支 `factor_contributions` 与 `TraceDrawer` 均可见其贡献与回测 WAPE 差。
- [ ] 修改事件日历「春节 uplift 30%」→ 重算分支后节前安全库存与净需求同步联动；修改换线矩阵或班次 → APS 排产与可执行计划表 100% 同步变化。
- [ ] `test_industry_caps_wired.py`：所有可见 `cap_*` 开关 100% 在后端有真实消费点，无空壳开关。
- [ ] `1440×900` 浏览器截图验证配置中心：第 1 级 5 域导航 + 第 2 级 2×3 摘要卡一屏完整展示无滚屏拥挤；点击进入第 3 级抽屉默认展开常用、折叠高级；点击 `[恢复行业默认]` 可还原行业包预设且业务代码无硬编码魔法数字。

---

## 3. 分阶段实施路线（建议总周期：16–20 人日）

| 阶段 | 范围 | 交付里程碑（老板/客户可感变化） | 预计周期 |
|---|---|---|---|
| **阶段 1：止血 + 自治上电** | WP-01 + WP-03（骨架）+ WP-02 最小分支表 | 旺季压测不再破坏正式库；登录与权限干净；每天 06:30 自动在分支算完 5 步，顶栏出现「待确认 M」，`/decisions` 可审 4 要素白盒卡并一键合并/撤销 | **4–5 天** |
| **阶段 2：Plan Branch 双向闭环** | WP-02 完整落地（增量快算 + Fork 重算 + 乐观锁 + 统一回滚 + 缓存联动） | 改天气、改安全线、改预测全走分支，500ms 出影响账单，改一处下游自动重算，0 并发脏写，0 缓存陈旧 | **4–5 天** |
| **阶段 3：食品厂硬核算法** | WP-04（模型安全库存）+ WP-05（运行时保质期/FEFO/真实齐套） | 假缺料与 ETA 冲突清零、QMS 隔离全拦、春节前安全线自动抬升且不超短保红线、APS 效期冲突平稳转分支选项 | **5–6 天** |
| **阶段 4：公式栏 + 配置收敛** | WP-06（`TraceDrawer`）+ WP-07（扩展 `feature_registry` + 事件日历 + 4 步加因子） | 全站核心数字 3 秒点开公式栏可钻取到源表；4 步无代码加因子；行业包实心化、无僵尸开关 | **4–5 天** |

---

## 4. 端到端验收矩阵（AC-01 ~ AC-18）

| 编号 | 验收场景 | 对应 WP | 自动化门禁 |
|---|---|---|---|
| AC-01 | 4 角色 × 4 工厂口径（`all/DG/FS/SZ`）跨 6 页比对 14 项核心指标，同名差 = 0；响应均含 `meta.version_id` / `trace_id` | WP-01 | `test_ssot_cross_page.py` |
| AC-02 | 旺季压测不改 `main` 工单；记分卡骨架屏 + P95 `<1.5s`；登录页无 `123456`；4 角色越权进权限页 | WP-01 | pytest + Playwright |
| AC-03 | 打开天气抽屉 3 次 DB 零写入；`POST /weather/refresh` 生成分支并附 6 项 `impact_json` | WP-02 | `test_plan_branch.py` |
| AC-04 | 交互 `precision="fast"` 试算 P95 `<800ms`；待确认分支修改 1 项自动 `fork_branch` 重算下游 | WP-02 | `test_plan_branch.py` |
| AC-05 | `merge_branch` 原子切版本 + `bump_write_version()`；并发同基线 Merge 第 2 笔返回 `409`；`revert_branch` 逐字段还原 | WP-02 | `test_plan_branch.py` |
| AC-06 | 6 周 Pre-build 后仍有净缺口的瓶颈周才触发反向产能选项（加班/外协/压需求） | WP-02 | `test_plan_branch.py` |
| AC-07 | 新库 `is_enabled=1`；L1 下 `POST /auto-plan/run` 停在 `awaiting_confirm` 不污染 `main`；前端确认 Merge 生效并写 KB + `decision_outcomes` | WP-03 | `test_autonomy_loop.py` + E2E |
| AC-08 | 切 L2（`exception_auto`）：护栏内自动合并且 48h 可一键 `Revert`；超阈值暂停进顶栏 `待确认 M`（按角色过滤） | WP-03 | `test_autonomy_loop.py` + E2E |
| AC-09 | 春节前 4 周模型安全库存中位数抬升 ≥20%、节后回落；短保 SKU `SS ≤ 保质期 cap`；`source=model` ≥ 90% | WP-04 | `test_safety_stock_engine.py` |
| AC-10 | 种子库重算：在途覆盖 `effective_gap=0`；QMS 隔离 4 张 MO 全拦；`开工日 < 缺料ETA` 已排齐套单 = 0；领料按 FEFO 排序 | WP-05 | `test_shelf_life_constraints.py` |
| AC-11 | 构造短保超渠道红线工单：APS 求解器有解不崩、标 `shelf_life_risk` 并生成 3 选项待确认分支 | WP-05 | `test_shelf_life_constraints.py` |
| AC-12 | 8 类节点 `GET /trace` 返回值与页面误差 `≤0.01`；`wo_schedule` 含 `binding` 约束；5 页前端点击 3s 内展开 `TraceDrawer` | WP-06 | `test_calc_trace.py` + E2E |
| AC-13 | AI 助手输出全部引用 `metrics_registry` / `trace_ref`，查不到明确答“查不到”，不幻觉另算数 | WP-06 | pytest |
| AC-14 | UI 4 步加外部因子 → 发布 → 出现在下版预测 `factor_contributions` 与 `TraceDrawer` | WP-07 | pytest + E2E |
| AC-15 | 预置 7 大节日；修改约束模板（班次/换线）后 APS 与可执行计划表 100% 同步；所有可见 `cap_*` 100% 后端接线 | WP-07 | `test_industry_caps_wired.py` |
| AC-16 | 全量 `pytest backend/tests` 0 failed；`npx tsc --noEmit` 0 error；`npm test` 全绿；`npm run build` 成功；`: any` = 0 | 全局 | CI Gate |
| AC-17 | 自动运行时间/频次、定时通知与免打扰顺延、合并前预警、超时自动合并宽限期（`work_hours_only` 计时 + 单分支暂停）均实时可配生效；高风险/冲突分支硬锁定永不超时自动合并，只升级催办 | WP-03 | `test_autonomy_schedule_config.py` + E2E |
| AC-18 | 配置中心 `1440×900` 呈一屏 1-2-3 级布局（5 域左导航 → 2×3 摘要卡 → 520px 抽屉常用展开/高级折叠），零拥挤滚屏；7 大类业务参数全部收敛三底座、零硬编码魔法数字，且支持一键恢复行业包默认 | WP-07 | Playwright 截图 + `test_config_zero_magic.py` |

---

## 5. 施工纪律与交付门禁（防回退）

1. **基线锁**：每个 WP 必须从 `main` 最新 commit 切出独立分支开发；任何补丁脚本强制校验 `EXPECTED_BASE_COMMIT`。
2. **零脏提交**：严禁提交 `.env`、`frontend/dist`、`.workbuddy/`、一次性 `apply_v*.py` 或 `sync_*.py`；所有测试在隔离临时库运行，不动本地 `var/platform.db`。
3. **特性开关兜底**：新增环境变量 `V15_PLAN_BRANCH_ENABLED=1`（默认开启），紧急异常时可一键切回旧直写路径（过渡 1 个版本后移除）。
4. **Windows CMD 标准验证与推送命令**（每次 WP 验收完执行）：
   ```bat
   cd /d e:\new && e:\new\.venv\Scripts\python.exe -m pytest backend/tests -q
   cd /d e:\new\frontend && call E:\WorkFiles\nodejs\npx.cmd tsc --noEmit && call E:\WorkFiles\nodejs\npm.cmd test && call E:\WorkFiles\nodejs\npm.cmd run build
   ```
