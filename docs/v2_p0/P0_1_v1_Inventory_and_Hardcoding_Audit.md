# SCM v2 P0-1：v1 全量表清单、CQRS 切分矩阵与硬编码清理审计

> **基线提交**：`repo222/main` @ `e25e9d5`（`scm_v2_architecture_and_engineering_rfc.md` 已冻结）  
> **扫描范围**：`backend/app/db/schema.sql`（实测 **197 张表**）、`backend/app/db/repositories/`（**11 个业务 Repository**）、硬编码扫描器与 **7 个种子脚本**（共 **3,096 行**）  
> **核心目标**：为 P1 阶段落地“**Apache Doris 只读数仓 + PostgreSQL 业务操作库与控制面**”提供零遗漏的逐表归属清单与去硬编码边界。

---

## 1. 审计总览：197 张表四类归属分布

| 分类 | 目标定位 | 表数量 | 占比 | P1/P2 处置动作 |
| :--- | :--- | :---: | :---: | :--- |
| **A 类：迁入 Apache Doris 数仓** | DWD 事实/主数据 + DWS 预聚合（只读） | **54** | 27.4% | 映射为 7 张 DWD + 2 张 DWS + 2 个语义视图；SCM 侧禁止写入 |
| **B 类：收口至 PG 控制面** | 配置中心、业务数据字典、AI 经验规则库 | **40** | 20.3% | 收口为 `cfg_control_plane_versions`、`cfg_business_dictionary`、`ai_experience_rules` |
| **C 类：保留在 PG 业务操作库** | 计划方案、工单包、审批、快照与审计 | **58** | 29.4% | 保留为事务型核心库，剥离只读主数据与库存查询 |
| **D 类：退役 / 归档清理** | v1 演示膨胀表、重复草稿/沙盒、旧编排壳 | **45** | 22.8% | v2 新库不建表；旧代码仅在 `SCM_DATA_SOURCE=local` 兼容期内冻结只读 |
| **合计** | **全量校验（零遗漏、零重复）** | **197** | **100.0%** | — |

---

## 2. 197 张表逐表归属清单

### 2.1 A 类：迁入 Apache Doris 数仓（54 张）

> 原则：凡属于 ERP / WMS / MES / QMS / SRM / CRM 产生的客观事实与基础主数据，统一由 Doris 承接，SCM 仅通过语义视图（`v_sem_*`）或 DWD/DWS 只读拉取。

| 目标 Doris 模型 | 对应 v1 原表（共 54 张） | 数量 | 迁入说明 |
| :--- | :--- | :---: | :--- |
| `dwd_scm_item_master` | `factories`, `warehouses`, `skus`, `sku_profiles`, `sku_profile_revisions`, `sku_unit_conversions`, `sku_warehouse_split`, `sku_inventory_params`, `sku_analog_map`, `npi_eol_lifecycle`, `materials`, `suppliers`, `supplier_sourcing_tiers`, `customers`, `channels`, `channel_distribution` | 16 | 统一为 SKU/物料/客户/渠道/工厂/仓库主数据宽表与维表，首列强制 `tenant_id` |
| `dwd_scm_bom_routing` | `bom_items`, `bom_versions`, `bom_stage_precedence`, `material_alternates`, `processes`, `routing_operations`, `process_line_compat`, `sku_line_rates`, `changeover_matrix`, `sku_changeover_matrix` | 10 | 工程 BOM、工艺路线、产线节拍与换型矩阵统一由数仓供数（控制面可覆盖微调） |
| `dwd_scm_sales_order` | `sales_orders`, `sales_order_headers`, `sales_order_deliveries`, `urgent_orders` | 4 | 客户订单头/行、交付与插单统一归一至订单事实表，`is_rush_order` 标识插单 |
| `dwd_scm_shipment_daily` | `sales_history`, `sales_shipments` | 2 | 历史日/周销量与实际发运事实，供 MTS 需求预测基线与交付率核算 |
| `dwd_scm_inventory_batch` + `dws_scm_inventory_available` | `finished_goods_inventory`, `finished_goods_batches`, `inventory_lots`, `material_inventory`, `material_lots`, `sfg_inventory`, `warehouse_sku_stock`, `stock_ledger`, `gov_wms_stock`, `dealer_channel_inventory` | 10 | 成品/半成品/原料批次库存与效期统一归一，由 `dws_scm_inventory_available` 预聚合可用库存与临期冻结量 |
| `dwd_scm_supply_in_transit` | `purchase_orders`, `purchase_receipts`, `drp_transit_orders`, `inter_plant_transfers`, `subcontract_orders`, `oem_subcontract_orders` | 6 | 采购在途、厂际调拨在途、委外加工在途统一归一为供给在途表 |
| `dwd_scm_exception_event` | `downtime_events`, `qms_quality_holds`, `quality_mrb_records`, `mes_production_reports`, `shopfloor_andon_reports`, `work_order_reports` | 6 | 设备停机、来料质检不合格/MRB 拦截、车间安灯与报工异常统一接入异常事实流 |

### 2.2 B 类：收口至 PG 控制面（配置中心 + 业务数据字典 + AI 经验规则库，40 张）

> 原则：首次开账一次性配置重资产（支持 Excel 模板/AI 抽取导入），日常运行仅做轻度微调；所有公式与名词解释统一由 `cfg_business_dictionary` 版本化下发，主界面零小字公式堆积。

| 目标 PG 控制面域 | 对应 v1 原表（共 40 张） | 数量 | 收口说明 |
| :--- | :--- | :---: | :--- |
| `cfg_control_plane_versions`（产线/班次/5M1E 约束） | `enterprise_config`, `production_lines`, `shifts_calendar`, `line_daily_calendar`, `line_weekly_calendar`, `aps_constraints`, `labor_skill_matrix`, `secondary_resources`, `sku_secondary_requirements`, `tooling_molds`, `storage_buffers`, `utility_constraints`, `subcontractor_calendars`, `equipment_spare_parts`, `equipment_pm_spares`, `equipment_mttr_history`, `customer_shelf_life_rules`, `channel_shelf_life_rules`, `channel_eligibility_rules`, `coproduct_rework_rules`, `alt_bom_rules`, `freight_matrix`, `safety_stock_schedules`, `material_safety_overrides` | 24 | 统一纳入版本化控制面配置中心（按 `tenant_id + effective_from` 生效），同时每日同步产线日历快照至 Doris `dws_scm_line_capacity_daily` |
| `cfg_business_dictionary`（业务数据字典与可配公式） | `metric_catalog`, `planning_policies`, `planning_feature_registry`, `gov_policies`, `gov_unit_conversions`, `alert_rules`, `autonomy_policy`, `autonomy_rules`, `factor_definitions`, `io_configs`, `llm_config`, `system_kv` | 12 | 指标定义、白话解释、可配公式（含版本号与 30 天影响预览）、MTS/MTO 策略参数与系统运行开关统一收口 |
| `ai_experience_rules`（AI 经验规则飞轮） | `knowledge_rules`, `kb_chunks`, `external_kb_sources`, `rule_doc_imports` | 4 | 升级为“自然语言 → 结构化软约束（默认带优先级权重）→ 冲突预检 → 人工确认生效”的经验规则库 |

### 2.3 C 类：保留在 PG 业务操作库（58 张）

> 原则：SCM 自身产出的计划版本、三方案对比、标准可执行工单包、审批流、操作快照与审计轨迹，全部保留在 PG 事务库。

| 业务子域 | 保留原表（共 58 张） | 数量 | 定位说明 |
| :--- | :--- | :---: | :--- |
| 需求计划与产销协同产出 | `forecast_baseline`, `forecast_versions`, `sku_consensus_overrides`, `sku_model_selection`, `sop_consensus`, `sop_consensus_split`, `sop_scenarios`, `sop_advices`, `sop_publish_log`, `consensus_edit_log`, `demand_events`, `event_calendar`, `event_weekly_impacts`, `sales_declarations`, `promo_lifecycle_campaigns` | 15 | MTS 预测基线、共识调整与营销活动计划（MTO 模式下预测权重自动置 0） |
| MPS/APS 排程方案与标准工单包 | `plan_versions`, `plan_branches`, `plan_change_notices`, `active_aps_meta`, `active_aps_schedule`, `aps_stability_locks`, `aps_wo_interventions`, `aps_load_profile_state`, `work_orders`, `pending_work_orders`, `mrp_purchase_orders`, `shortage_allocations`, `atp_soft_pegs`, `customer_batch_locks`, `safety_stock_borrows`, `scrap_replenish_orders`, `sku_repack_transfers`, `near_expiry_disposal_orders`, `batch_genealogy`, `logistics_dispatch_loads` | 20 | 排程结果、齐套锁定与 Phase 1 标准可执行工单包（`scm_plan_runs` / `scm_plan_scenarios` / `scm_work_order_packages` 将逐步收敛上述碎片表） |
| 审批、协同、快照与审计 | `local_users`, `audit_logs`, `operation_snapshots`, `decision_outcomes`, `deviation_causes`, `kpi_snapshots_history`, `alt_bom_approvals`, `drp_approvals`, `gov_change_requests`, `gov_quarantine`, `gov_flags`, `gov_recon_daily`, `review_todos`, `collaboration_todos`, `object_comments`, `notification_states`, `user_notification_states`, `async_jobs`, `agent_runs`, `agent_actions`, `ai_clarifications`, `trace_spans`, `trace_feedback` | 23 | 全链路审签留痕、异常复盘归因、四段式决策简报轨迹与多租户审计 |

### 2.4 D 类：退役 / 归档清理（45 张）

> 原则：v1 迭代中沉淀的重复草稿/沙盒壳、旧编排算子表、演示种子状态、外部连接器空壳与非 Phase 1 概念表，在 v2 精简架构中不再新建，避免系统“像开飞机一样复杂”。

| 退役原因 | 原表清单（共 45 张） | 数量 | 清理策略 |
| :--- | :--- | :---: | :--- |
| 旧版编排/草稿/沙盒冗余壳 | `aps_draft_runs`, `aps_orchestration_operators`, `aps_playbooks`, `cleaning_draft_runs`, `cleaning_logs`, `cleaning_operators`, `cleaning_playbooks`, `demand_draft_runs`, `demand_orchestration_operators`, `demand_playbooks`, `pipeline_batches`, `pipeline_steps`, `sandbox_saved_scenarios`, `sandbox_sessions`, `whatif_options`, `auto_plan_runs`, `auto_plan_schedule`, `autonomy_green_digest` | 18 | 由 v2 统一 `scm_plan_runs` + `scm_plan_scenarios`（A/B/C 三方案）替代 |
| v1 外部直连/数据摄取/影子运行壳 | `connector_outbox`, `connector_sync_logs`, `data_sources`, `entity_id_mapping`, `external_connectors`, `gov_shadow_runs`, `ingestion_jobs`, `ingestion_recipes`, `ingestion_rollback_snapshots`, `shadow_run_snapshots` | 10 | Phase 1 数据统一由 Doris 供数、产出为标准工单包，不保留重型外连同步壳 |
| 演示因子/天气/情报/成本/ESG 原型表 | `factor_category_scores`, `factor_contributions`, `factor_logs`, `factor_pool`, `factor_values`, `industry_intel_batches`, `industry_intel_items`, `model_pool`, `weather_cache`, `weather_demand_adjustments`, `esg_carbon_ledger`, `sku_cost_variance_ledger`, `cockpit_alert_resolutions`, `executive_share_links` | 14 | 非 Phase 1 排程主链路（利润/财务仅在 Doris 语义视图预留 `profit_amount_nullable` 联表槽位） |
| 本地演示种子状态与元数据壳 | `meta`, `seed_state`, `system_seed_flags` | 3 | 仅用于 `SCM_DATA_SOURCE=local` 测试模式，生产 `doris` 模式彻底禁用 |

---

## 3. 11 个 Repository 的 CQRS 切分矩阵（P1 改造蓝图）

| Repository 文件 | 当前引用表数 | v2 目标数据源 | P1 切分动作 |
| :--- | :---: | :--- | :--- |
| `sku_repo.py` | 2 | **Doris 只读** | 通过 `warehouse_client` 查询 `dwd_scm_item_master` |
| `inventory_repo.py` | 11 | **Doris 只读（库存）+ PG（软锁定）** | 现货/批次/在途改读 `dws_scm_inventory_available` 与 `dwd_scm_supply_in_transit`；`atp_soft_pegs` 保留在 PG |
| `mfg_engineering_repo.py` | 9 | **Doris 只读 + PG 控制面覆写** | BOM/工艺/换型基准改读 `dwd_scm_bom_routing`，叠加 `cfg_control_plane_versions` 生效覆写 |
| `master_repo.py` | 7 | **拆分：Doris 只读 + PG 控制面** | 工厂/仓库/SKU 读 Doris；产线配置迁至控制面；工单归入 `work_order_repo` |
| `capacity_repo.py` | 4 | **PG 控制面写 + Doris DWS 读** | 产线/班次/日历由控制面维护并同步 `dws_scm_line_capacity_daily`；停机异常读 `dwd_scm_exception_event` |
| `demand_forecast_repo.py` | 14 | **Doris 事实读 + PG 计划写** | `sales_history` 读 `dwd_scm_shipment_daily`；预测结果与共识调整写 PG；剥离旧清洗/因子表 |
| `work_order_repo.py` | 8 | **Doris 订单读 + PG 工单写** | `sales_orders` 读 `dwd_scm_sales_order`；排程工单与标准工单包写 PG |
| `aps_schedule_repo.py` | 4 | **PG 业务操作库** | 保留在 PG，按 `run_id` / `scenario_code (A/B/C)` 重构，消除单表覆盖风险 |
| `enterprise_config_repo.py` | 3 | **PG 控制面** | 收口至 `cfg_control_plane_versions` 与 `cfg_business_dictionary` |
| `knowledge_rule_repo.py` | 2 | **PG AI 经验库** | 升级为 `ai_experience_rules`，补齐软硬约束分类、优先级权重与冲突检测状态 |
| `platform_ops_repo.py` | 15 | **PG 业务操作库（瘦身）** | 保留 `audit_logs`、`operation_snapshots`、`plan_versions`、`review_todos`、`trace_spans`；退役 `connector_outbox`、`pipeline_*` 等壳表 |

---

## 4. 硬编码与演示种子清理审计

### 4.1 静态硬编码扫描复核（`test_wave0_ratchets.py` + 人工核验）

| 检查维度 | 扫描命中数 | 核验结论与处置动作 |
| :--- | :---: | :--- |
| `base_date_literal`（写死日期基准） | **0** | 通过，无残留 |
| `company_name`（写死演示企业名） | **0** | 通过，无残留 |
| `factory_codes`（写死工厂编号） | **0** | 通过，无残留 |
| `food_categories`（写死食品品类） | **0** | 通过，无残留 |
| `sku_100x`（写死演示 SKU 编号） | **0** | 通过，无残留 |
| `multi_writer_tables`（多写入源冲突表） | **0** | 通过，单写入边界清晰 |
| `line_codes`（`\bL\d{1,2}\b` 正则命中） | **21**（1 文件） | **人工复核为误报**：全部命中位于 `backend/app/services/enterprise_kb_bridge.py`，实际为知识库文档权威度分级（`L1` 红头文件 > `L2` 协议 > `L3` 纪要 > `L4` 群聊），**并非产线编号硬编码**。P1 需在扫描器白名单中排除 `AUTHORITY_RANK` / `authority_level` 字段，防止误改。 |

### 4.2 必须与 Doris 模式彻底隔离的 7 个演示种子脚本（共 3,096 行）

在 `SCM_DATA_SOURCE=doris` 模式下，以下 7 个种子脚本**严禁自动导入或回退触发**（仅允许在 `SCM_DATA_SOURCE=local` 且显式开启 `SCM_ALLOW_DEMO_SEED=true` 时用于离线开发/单测）：

| 文件路径 | 代码行数 | 当前作用 | v2 处置策略 |
| :--- | :---: | :--- | :--- |
| `backend/app/services/food_factory_seed.py` | 1,729 | 食品工厂演示主数据/产线/订单注入 | 仅限 `local` 模式；由 P0-3 黄金样本 CSV/SQL 替代作为 Doris 验算夹具 |
| `backend/app/db/wave4a_seed.py` | 425 | Wave 4A 演示数据补全 | 冻结隔离，`doris` 模式下禁止加载 |
| `backend/app/services/sop_inventory_seed.py` | 331 | S&OP 与批次库存演示数据 | 冻结隔离，改由 Doris `dwd_scm_inventory_batch` 供数 |
| `backend/app/db/wave4b_seed.py` | 217 | Wave 4B 演示数据补全 | 冻结隔离，`doris` 模式下禁止加载 |
| `backend/app/services/consensus_commercial_seed.py` | 202 | 商业预测共识演示数据 | 冻结隔离，`doris` 模式下禁止加载 |
| `backend/app/db/wave4c_seed.py` | 138 | Wave 4C 演示数据补全 | 冻结隔离，`doris` 模式下禁止加载 |
| `backend/app/db/seed_state.py` | 54 | 种子执行状态门禁 | 升级为 `SCM_DATA_SOURCE` 强门禁：当为 `doris` 时直接阻断任何本地种子写入 |

---

## 5. P0-1 验收门禁（Checklist）

- [x] `schema.sql` 全量 **197 张表** 100% 归类完毕（A:54 + B:40 + C:58 + D:45 = 197，零遗漏、零重复）。
- [x] **11 个 Repository** 的 CQRS 读写切分路径明确。
- [x] 硬编码扫描结果逐项复核完成（确认 `enterprise_kb_bridge.py` 21 处命中为文档权威度分级误报，并锁定 7 个共 3,096 行种子脚本的隔离门禁）。
- [ ] 下一步（P0-2）：使用本地单节点 Apache Doris 启动套件与标准 DDL（`docker-compose.doris.yml` + `doris_v2_init_ddl.sql` + `pg_v2_control_plane_ddl.sql`）完成本地建仓验通。
