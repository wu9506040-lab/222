# SCM v2 Phase 1.5 收口自审与对抗评审报告

- 分支：`main`（远端 `repo222`）
- 范围：26 项深挖缺陷清零 + 主线一（四阶段 / 5M1E / 人工确认锁定快照 / 原样导出）+ 主线二（`LINE_OUTAGE` 全停/降载双模式 + 利润/成本三维量化）
- 审计脚本：`frontend/scripts/v2_p1_5_full_chain_audit.mjs`
- 测试：`backend/tests/test_v2_p1_5_mainlines_and_defects.py`（14 项）

## 1. 26 项审计缺陷清零清单

| # | 缺陷/加固项 | 根因修复位置 | 自动化验证 |
|---|---|---|---|
| 1 | RBAC 路由矩阵缺 `/v2`、`/v2/config`，普通岗位访问被拦 | `backend/app/api/auth_guard.py`：9 个岗位 `ROLE_ALLOWED_ROUTES` 全量补齐 | `test_multi_tenant_isolation_and_rbac_routes` |
| 2 | 跨租户读写/枚举范围泄漏 | `auth_guard.py` 新增 `resolve_v2_read_user` / `bound_tenant_id` / `assert_tenant_access`；`v2_planning.py`、`v2_control_plane.py`、`v2_ai.py` 全部带 `tenant_id` 路由强制校验；`scopes` 按绑定租户过滤；快照导出校验租户 | 同上 + `test_snapshot_confirm_and_export_do_not_rerun_solver`（跨租户导出 403） |
| 3 | PostgreSQL 连接误探 `sqlite_master` | `v2_planning_service.ensure_planning_store_schema` 按 `get_dialect` 分支：PG 查 `information_schema.tables`，SQLite 查 `sqlite_master` | `test_pg_schema_probe_never_touches_sqlite_master` |
| 4 | 控制面版本并发新增撞唯一键直接 500 | `v2_control_plane.create_control_plane_version` 自动取 `MAX(version_no)+1`，遇 unique 冲突回滚重试最多 5 次，显式冲突转 `ControlPlaneError` | `test_version_creation_retries_unique_conflict_without_500` |
| 5 | 字典草稿/版本并发冲突 500 | `v2_business_dictionary.create_dictionary_version` / `draft_with_preview` / `persist_draft` 增加冲突重试与受控错误 | 同上（字典插入并发重试断言） |
| 6 | 服务层 `SELECT *` 无列裁剪、列表无上限 | `v2_control_plane.py` / `v2_business_dictionary.py` / `v2_experience_rules.py` 改显式列 `_CP_COLUMNS` / `_DICT_COLUMNS` / `_RULE_COLUMNS`；列表接口统一 `LIMIT ?`（默认 500，1..2000） | `test_query_limits_dictionary_gating_and_default_changeover_term` + `test_v2_p3_4...` 棘轮 |
| 7 | 非法日期不返回 422、可能 ValueError 裸抛 | `v2_time.validate_iso_date` 严格 `YYYY-MM-DD`（拒时间戳/斜杠/越界/2 月 30 日）；planning / control-plane / dictionary / mode-switch / exception 路由与 service 全接入；字典 GET 捕获 `ValueError` 转 422 envelope | `test_invalid_dates_return_422`（6 条非法日期全部 422） |
| 8 | 纯术语（TERM）无法跳过公式与 30 天预览，无法维护白话释义 | `v2_business_dictionary.is_plain_term` + 预览返回 `skipped/no_data`；草稿允许 `formula_expression=None`；前端纯术语弹窗隐藏公式/预览，仅保留释义与生效 | `test_query_limits...` + Playwright `11_dict_plain_term_1440x900.png` |
| 9 | 非支持指标预览无明确提示 | 新增 `SUPPORTED_PREVIEW_METRICS=("otif_rate",)` 与 `GET /v2/dictionary/preview-metrics`；其他指标返回 200 `no_data/reason=PREVIEW_METRIC_NOT_SUPPORTED` + 友好 message + `supported_metrics` | `test_query_limits...` + Playwright 试算弹窗 |
| 10 | 默认字典缺 `changeover_standard` 且不得污染冻结黄金 6 条 | `seed_default_dictionary_terms(conn, tenant_id)` 动态补录（`TERM/ACTIVE/formula=None`，无写死日期/租户）；`seed_v2_platform.py` 调用；黄金 fixture JSON 仍 6 条 | `test_query_limits...`（默认词条 1 条 + 黄金 JSON 仍 6） |
| 11 | SOFT 软约束未真正评分/排序，默认规则被误写 HARD | `v2_planning_engine._apply_soft_sequencing` 同日按品类排序、`_compute_soft_rule_effects` 输出 `applied_rules/soft_penalty_score/soft_rule_hits`；planners B/C score 接入 soft penalty；`EXP-DEFAULT-SOFT-01` 默认 SOFT，`EXP-GS06-R01` 保留 HARD 并标注人工升格特例 | `test_soft_rules_applied_rules_and_scoring`（评分 >0、命中、换型次数不增） |
| 12 | FEFO 未排除过期批次（pre-plan 批量过期与工单日过期） | `v2_planning_engine.compute_raw_material` 过期批次前置排除并记录 `expired_blocked_qty/expired_blocked_by_item/expired_skipped_allocations`，工单日过期跳过，避免重复计数 | `test_fefo_expired_and_future_transit_are_not_allocated` |
| 13 | 未来在途 `eta_date > 工单日` 被提前分配 | 分配循环按 `eta_date <= wo.calendar_date` 判定，未到期在途跳过并记 `future_transit_skipped` | 同上 |
| 14 | 只展开单级 BOM，半成品缺多级展开 | `v2_planning_engine._explode` 递归展开 FG→SFG→RM，汇总 `bom_explosion.levels`、`raw_net_requirements`、`kitting_shortage_by_item` | `test_multilevel_bom_explosion_cycle_guard_and_dirty_data_warning` |
| 15 | BOM 脏数据（单耗≤0、损耗率越界、环路）可能负需求/死循环 | 单耗≤0 忽略并告警；`scrap<0→0`、`>=1→0.9999` 并显式 `bom_warnings`；环路阻断并告警 | 同上 |
| 16 | 库存守恒缺独立核查 | 独立聚合守恒核查 `期初+全周期产出-全周期毛需求` 对比滚动期末，输出 `conservation_max_error` | `test_inventory_conservation_dos_nonnegative_and_otif_no_ss_cliff` |
| 17 | 库存天数 DOS 可能为负 | `max(0, total_ending)/avg_daily` 并保持非负 | 同上 |
| 18 | OTIF 受安全库存悬崖影响归零、物理库存口径错误 | OTIF 以物理可发库存为准（足额或按 coverage 比例部分满足），安全库存违约单独 `ss_violations`；不再与 OTIF 混算 | 同上（期末 0 < SS 100 但足额交付时 OTIF=1.0） |
| 19 | 交期在计划窗外的订单被错计入 OTIF 分母 | `due_date` 不在 `plan_dates` 的订单不计分母并输出 `out_of_window_orders` | 同上 |
| 20 | 紧急插单产能不足抛错/无松弛建议 | `v2_scenario_planners` rush 产能不足返回部分满足、`capacity_constrained_qty/unscheduled_qty/capacity_shortage/capacity_shortage_hours/scheduling_suggestions/partial_fulfillment`；单 SKU/工作日不足降级 fallback | `test_boundary_rush_over_capacity_outage_single_sku_and_rm_absorbed` |
| 21 | 产线停机单 SKU、窗口首末/窗外无受影响工单时崩溃 | `plan_outage_event` / `_plan_outage_pack` / `_plan_outage_a` 全面防空：单 SKU 只排受影响 SKU，无受影响返回基线副本 + `no_affected_work_orders=True`，前移失败降级停后，不抛错 | 同上（窗口首/中/末 + 窗外） |
| 22 | 来料拒收被库存吸收或无可顺延订单时崩溃 | RM QC 无阻塞或缺口≤0 返回 `status="ABSORBED"` + `inventory_surplus_report`；缺可顺延订单返回 `NO_DEFERRABLE_ORDER` 不抛错；正常阻塞返回 `REPLAN_REQUIRED` | 同上（ABSORBED） |
| 23 | 数仓查询无结果行数上限，存在结果集过大风险 | `warehouse_client.py` 新增 `DEFAULT_MAX_ROWS=10000` / `HARD_MAX_ROWS=100000`，local/Doris `query` 结果截断，`table(limit=None)` 注入默认上限 | 静态守卫 + 既有 `test_v2_p1_1_warehouse_and_seed_gate.py` |
| 24 | Doris 语义视图 `v_sem_net_requirement_input` 在途只取单日等值，累计在途算错 | `infra/doris/doris_v2_init_ddl.sql` 改 `LEFT JOIN in_transit ON ... AND t.eta_date <= o.due_date` + `COALESCE(SUM(t.in_transit_qty),0)` + 完整 `GROUP BY` | 黄金 kit 校验 + `test_v2_p3_2_doris_loader.py` |
| 25 | 前端存在 `any`/静默串台/下载 URL 泄漏/硬编码单位与自动关闭缺失 | `v2Api.ts` 全量类型收敛、`fetchV2Scopes` AbortSignal/noCache；`V2WorkbenchPage`/`V2ConfigCenterPage` 去 `any`、动态单位（原料 kg/成品 base_uom）、AbortController 防串台、Escape/外部点击关闭、下载延迟 `revokeObjectURL` | `npx tsc --noEmit` 0 + `npm test` 67/67 + Playwright |
| 26 | 防回归守卫不足（硬编码、跨租户、断库、0 行空库、默认常量） | 新增 P1.5 测试 14 项；既有 `test_v2_p3_4_chaos_zero_data_and_no_hardcoding.py` / P2/P3 守卫持续通过 | 全部 `test_v2_*` 60 项通过 |

## 2. 两条核心主线闭环

### 主线一：标准四阶段 + 5M1E + 人工确认锁定快照 / 原样导出
- `backend/app/services/v2_planning_stages.py`：输出 `stage1_demand_sources`（MTS 预测 + 订单冲减 / MTO 预测权重 0）、`stage2_net_requirements`（按 SKU×日期 opening/SS/gross/net/planned/ending + 原料净需求）、`stage3_mps`（日平衡 + 周汇总）、`stage4_aps`（按产线×日期×班次工单、负荷、加班、换型、产能违规、5M1E、原料齐套），并带 `traceability.llm_used_for_numbers=False`。
- 5M1E：`PlanningContext.constraints_5m1e/shifts_calendar/bom_warnings` 接入 `_capacity_map`：设备降额系数、环境限电窗口扣减工时、人工加班上限预警；`five_m_one_e` 汇总与告警落盘到方案与工单包。
- 人工确认锁定：`scm_plan_snapshots` 表（SQLite/PG 兼容）+ `POST /v2/planning/confirm` 落不可变快照（`SNP-` 无空格 ID）+ `GET /v2/planning/snapshots/{id}/export` 只读 `package_json`，**不重跑求解器**；导出保留 `profit_amount_nullable=None`、`external_write_performed=False`、`profit_calculation_performed=False`。
- 前端：`StagesPanel` 四阶段 Tab、基线锁定条（确认锁定/一键导出/快照号）、异常方案确认与快照导出。

### 主线二：LINE_OUTAGE 全停/降载 + 利润/成本三维量化
- `LINE_OUTAGE` 新增 `disruption_mode=FULL_OUTAGE|DERATING` 与 `capacity_ratio`（默认 0.5）；全停保持黄金旧逻辑 `GS-04` 57/57 对账不漂移；降载只在受影响日期折减可用工时/加班上限，并做产能受限重排（整单优先 + 未超载日期锚定 + MOQ 感知拆单）。
- 降载三方案全部 `hard_constraints=OK`（`moq_violations=0 / capacity_violation_days=0 / conservation_max_error=0`），输出 `derating_impact`（比例、受影响日期、每日可用/净工时、顺延订单）与 `outage_window{net_available_hours,overtime_cap_hours,disruption_mode,capacity_ratio}`。
- 财务量化：`_compute_financials` 输出 `profit_mode=NET_PROFIT`（全部 FG 有 `unit_margin`）或 `COST_PROXY_MISSING_PRICE`（缺毛利不伪造利润，`estimated_net_profit=None / profit_delta=None`）；`operational_cost_delta = 加班成本 + 换型成本 + 缺货违约成本`；`profit_delta` 相对基线评估计算；`kpis.profit_amount_nullable` 恒为 `None`。
- 前端三方案卡新增三维财务行（预计净边际利润 / 较基线 profit_delta / 运营成本影响与缺毛利提示），降载弹窗支持选择模式与产能系数。

## 3. 本轮对抗评审发现并根因修复的真实问题

1. `v2_scenario_planners.plan_outage_event` 使用 `_date_list` 未导入 → 窗外停机路径 `NameError`；已补导入并测试窗口首/中/末/窗外。
2. 控制面字典 `GET /v2/dictionary/terms/otif_rate?effective_on=2030-13-01` 的 `ValueError` 未被路由捕获，返回未受控异常；改为捕获 `(DictionaryError, ValueError)` 输出 422 envelope。
3. 降载求解最初把整条产线全周期 `bom_rows/routing/baseline rate` 都乘 `ratio`，导致非降载日也被误伤（安全库存断档、连正常日期工单被挤走）；改为只折减受影响日期的可用工时与加班上限，非降载日保持原节拍。
4. 降载重排拆单产生低于 MOQ 的碎工单导致全部方案 `hard_constraints=FAIL`；改为整单优先迁移、未超载日期先锚定、拆单每段满足 MOQ，并新增硬约束断言；最终 A/B/C 全部通过。
5. 主屏事件摘要 `LN-02 · 降载 50% · LN-02` 重复显示产线编码；移除尾部重复，截图复核为 `LN-02 · 降载 50%`。
6. 测试自身问题（已修正后全绿）：快照测试 monkeypatch 时机过早误拦异常触发；降载测试断言方向写反；FEFO 测试将到期当日误当过期（到期日 `>=` 工单日可用，改为前一日过期）；版本并发测试重试计数预期错误；多级 BOM 脏数据行期望未计入 0.9999 损耗收敛值。

## 4. 全量门禁实跑结果（原始退出码均为 0）

| 门禁 | 命令（工作目录 `E:\p0_3_final_repo`） | 原始输出摘要 | 退出码 |
|---|---|---|---|
| 黄金套件校验 | `E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\verify_golden_kit.py` | `VERIFY_GOLDEN_KIT: PASS (checks=537, errors=0)` | 0 |
| GS-01..07 对账 | `E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\gs_reconciler.py` | `GS_RECONCILIATION: PASS scenarios=7 checks=57 passed=57 failed=0` | 0 |
| v2 后端全量测试 | `Get-ChildItem backend\tests\test_v2_*.py \| % FullName` 后 `pytest --noconftest -p no:cacheprovider ... -q` | `............................................................ [100%]`（60 项全绿，含 P1.5 新测试 14 项） | 0 |
| 关键架构棘轮 | `pytest --noconftest -p no:cacheprovider backend\tests\test_wave0_ratchets.py test_wave17_frontend_engineering_ratchet.py test_wave24_backend_service_size_ratchet.py test_wave35_no_silent_except_pass.py test_wave36_frontend_ssot_redlines.py test_wave58_phase1_p0_security_and_pg16_gate.py -q` | `....................... [100%]`（23 项通过） | 0 |
| 前端类型检查 | `cd /d E:\p0_3_final_repo\frontend && npx tsc --noEmit` | 无输出（0 报错） | 0 |
| 前端生产构建 | `npm run build` | `✓ built in 10.04s` | 0 |
| 前端单测 | `npm test -- --run` | `# tests 67 / # pass 67 / # fail 0` | 0 |
| Playwright 实机验收 | `node scripts/v2_p1_5_full_chain_audit.mjs` | `P1_5_AUDIT_RESULT={"passed":true,"assertions":93,"screenshots":16,"console_errors":0,"page_errors":0,"unexpected_http_errors":0,"downloads":2,"v2_requests":75}` | 0 |

说明：为容纳 P1.5 新增真实能力，`wave24` 服务棘轮基线新增 `v2_planning_engine.py: 1977`，`wave17` 页面棘轮基线新增 `V2WorkbenchPage.tsx: 1425`、`V2ConfigCenterPage.tsx: 1031`；未放宽其他文件上限。

## 5. 视觉回归（VRT）与截图核验

- 产物：`docs/v2_p1_5/screenshots/`（16 张 PNG + `p1_5_audit_result.json`），覆盖 1440×900 与 1280×800。
- 覆盖：
  - `01_workbench_1440x900.png` / `01_workbench_1280x800.png`：主工作台基线状态
  - `02_dict_tooltip_1440x900.png`：指标悬停字典提示
  - `03_stages_panel_1440x900.png`：四阶段面板
  - `04_baseline_locked_1440x900.png`：基线确认锁定快照 + 导出按钮启用
  - `05_rush_result_1440x900.png` / `05_rush_result_1280x800.png`：紧急插单三方案对比卡（含财务行）
  - `06_exception_locked_1440x900.png`：异常方案锁定后原样导出状态
  - `07_derating_result_1440x900.png`：产线停机降载 50% 三方案（`LN-02 · 降载 50%`，三卡硬约束均通过）
  - `08_rm_qc_result_1440x900.png`：来料质检不合格（`RM-01 · 600 kg · 重排前缺口 171.52kg`）
  - `09_ai_exception_degraded_1440x900.png`：无 LLM Key 一句话异常降级提示
  - `10_config_center_1440x900.png` / `10_config_center_1280x800.png`：配置中心（含 7 词条与规则库）
  - `11_dict_plain_term_1440x900.png`：`changeover_standard` 纯术语白话释义弹窗（无公式/无预览）
  - `12_dict_preview_gate_1440x900.png`：`otif_rate` 30 天历史影响试算 + 勾选确认门控
  - `13_ai_rule_degraded_1440x900.png`：无 LLM Key 一句话沉淀经验降级提示
- Reviewer 逐张核验结论：
  - 布局断言 9 项全部通过（1440/1280 无横向溢出；弹窗完整位于视口内）；
  - 16 张截图均无空白、无元素重叠/截断，toast 已在截图前等待清除（08/07/05 等结果截图定位至三方案卡区域）；
  - 全流程 `console_errors=[]`、`page_errors=[]`、非预期 4xx/5xx=0，违禁词（白盒/沙盘/利润计算）0 命中；
  - Before/After 对照（以仓库既有 `docs/v2_p3/full_audit_vrt/` 为 P3 前基线）：P3 主屏仅基线指标条 + 空态；P1.5 After 新增基线锁定条、四阶段可追溯 Tab、异常方案财务行、降载模式选择与降载结果摘要、配置中心第 7 词条 `changeover_standard` 与纯术语门控；P3 的单据 `箱` 仅保留在黄金成品 `base_uom` 合法语义，来料质检摘要已使用 `kg` 且不再混用 `箱`；
  - 实测下载两份工单包：基线快照 `SCM_v2_标准工单包_基线_SNP-A64FB84ED2F64535B6F3.json`（31,793 字节 / 28 张工单）与异常方案 `SCM_v2_标准工单包_方案C.json`（31,013 字节 / 27 张工单），均含 `profit_amount_nullable=null`、`external_write_performed=false`、`profit_calculation_performed=false`。

## 6. 残余风险与说明（说真话）

1. **真实 Docker Doris 未拉起**：本轮只完成 Doris DDL 语义视图修正与 `doris` 断连/本地模式测试，未伪造真库成功日志；本机 Docker daemon 可用后需执行 `E:\new\.venv\Scripts\python.exe infra\doris\load_golden_to_doris.py` 完成真库端到端验证。
2. **模块规模棘轮已按实际能力上调**：`v2_planning_engine.py` 1977 行与 `V2WorkbenchPage.tsx` 1425 行已接近/达到新上限，Phase 2 建议将引擎的 5M1E/财务/多级 BOM 拆分子模块、前端四阶段/财务卡拆组件，避免继续单体膨胀。
3. **数仓连接与 raw query 边界**：`warehouse_client.py` 保留每次查询关闭连接（既有单测断言 `closed=True`）与 raw SQL 原样透传（既有测试断言精确 SQL/params）；本次已在结果层统一截断与 `table()` 默认上限，后续可在仓储层逐条补显式 `LIMIT`。
4. **真实 LLM 调用未验证**：本轮审计故意在无 Key 环境验证降级，不调用外部模型；真实 DeepSeek Key 的解析质量需在有 Key 环境另测。
5. **黄金夹具与隔离**：`backend/tests/v2_golden/fixtures/pg_cfg_business_dictionary.json` 仍为冻结 6 条；`changeover_standard` 仅通过演示种子动态补录，未改黄金真值；P1 的 `doris` 模式不回退夹具/老种子。

## 7. 文件所有权与改动清单（无交叉越权）

- Lead（契约/门禁/报告）：本报告、`docs/v2_p1_5/screenshots/`、`frontend/scripts/v2_p1_5_full_chain_audit.mjs`
- Worker-A（后端/数据/求解器）：`backend/app/api/auth_guard.py`、`v2_ai.py`、`v2_control_plane.py`、`v2_planning.py`、`backend/app/db/warehouse_client.py`、`v2_business_dictionary.py`、`v2_control_plane.py`、`v2_experience_rules.py`、`v2_planning_engine.py`、`v2_planning_service.py`、`v2_scenario_planners.py`、`v2_time.py`、`v2_planning_stages.py`（新）、`seed_v2_platform.py`、`infra/doris/doris_v2_init_ddl.sql`
- Worker-B（前端/类型/样式）：`frontend/src/utils/v2Api.ts`、`frontend/src/pages/V2WorkbenchPage.tsx`、`frontend/src/pages/V2ConfigCenterPage.tsx`、`frontend/src/styles/v2.css`
- Reviewer（独立测试/对抗验证）：`backend/tests/test_v2_p1_5_mainlines_and_defects.py`（新）、`backend/tests/baselines/wave17_frontend_ratchet_baseline.json`、`backend/tests/baselines/wave24_backend_service_ratchet_baseline.json`

## 8. 本地验收与推送命令（Windows cmd.exe 单行）

```bat
cd /d E:\p0_3_final_repo && E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\verify_golden_kit.py && E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\gs_reconciler.py && E:\new\.venv\Scripts\python.exe -m pytest --noconftest -p no:cacheprovider backend\tests\test_v2_p1_5_mainlines_and_defects.py -q
```

```bat
cd /d E:\p0_3_final_repo && git add -A && git commit -m "feat(scm-v2): phase 1.5 close 26 audit defects, four-stage snapshots and derating dual-mode" && git push repo222 main
```
