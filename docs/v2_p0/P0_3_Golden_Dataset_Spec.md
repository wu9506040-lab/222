# SCM v2 P0-3 黄金数据集规格书（Golden Dataset Spec）

| 文档属性 | 内容 |
| :--- | :--- |
| 文档编号 | P0-3-SPEC-001 |
| 当前版本 | v1.0.2（S1 冻结稿 + S2 数据落地勘误回补 + P0-3-Final 路径/默认 SOFT 规则/断言收口） |
| 基线提交 | `repo222/main` @ `fbfe2ae` |
| 上游依据 | `scm_v2_architecture_and_engineering_rfc.md`（RFC-SCM-V2-001）、`docs/v2_p0/P0_1_v1_Inventory_and_Hardcoding_Audit.md`、`infra/doris/doris_v2_init_ddl.sql`、`infra/postgres/pg_v2_control_plane_ddl.sql` |
| 负责角色 | Lead（规格冻结） |
| 下游使用 | P0-3 的 S2 夹具、S3 手算真值表、S4 黄金验收场景、S5 校验器、P1 Doris 灌数对账、P2 自动化验收 |

## 1. 目的与范围

### 1.1 目的

冻结一份「1 工厂 × 2 周计划期 × 6 个成品 SKU（含 MTS 与 MTO）× 3 条产线」的黄金数据集规格：

- 作为 **S2 输入夹具** 的唯一建数依据（Doris 物理表按 DDL 列顺序落 CSV，PG 控制面落 JSON）；
- 作为 **S3 Excel 手算真值表** 的唯一公式口径依据；
- 作为 **S4 GS-01–GS-07 黄金验收场景** 的唯一输入与断言依据；
- 作为 **P1 Doris 底座**「读数仓与手算底账偏差 = 0」和 **P2 求解器** 自动化考卷的共同基准。

### 1.2 范围边界

- 本规格只定义数据、字段映射、确定性公式口径与验收用例概要，不定义求解器代码结构、函数名、类名与前端实现。
- 不涉及利润计算：`profit_amount_nullable` 在数据集中恒为空值（NULL），方案对比页签只标注「待接驾驶舱统一口径」，不编造利润数字。
- 不涉及外部 ERP / MES / QMS 直写：工单包只作为黄金数据集期望输出之一。
- 不修改 `infra/` 下两份 DDL；RFC 与 DDL 的差异全部登记在 §12 勘误清单，待用户后续裁决。

### 1.3 S1 冻结口径（对应上一轮已获批的裁决项）

| 编号 | 冻结口径 | 依据 |
| :--- | :--- | :--- |
| DEC-01 | 物理表名、列名、枚举以 `infra/` 已提交 DDL 为准；业务语义以 RFC 为准；RFC 要求但 DDL 缺失的列只列勘误清单，不擅自改 DDL | 用户同意 + RFC 契约优先 |
| DEC-02 | 质检状态物理枚举采用 DDL：`AVAILABLE / QUARANTINE / REJECTED / EXPIRED`；业务规则统一表述为「非 `AVAILABLE` 不计入可用库存」；GS-05 的「NG 批次可用量 = 0」映射为 `REJECTED` 批次可用量 = 0 | 本规格 §12 E-01 |
| DEC-03 | `plan_mode` 不写入 `dwd_scm_item_master`（DDL 无此列），由 PG 控制面 `cfg_control_plane_versions` 的 `PLANNING_MODE` 载荷决定；该缺口列入 DDL 勘误 | 本规格 §12 E-02 |
| DEC-04 | 库存天数 `inventory_dos_days` = 期末可用库存 ÷ 周期日均需求（成品口径，按 SKU 与工厂汇总同时给出）；订单满足率 `otif_rate` = 按期足量交付数量 ÷ 到期应交付数量（数量加权） | 用户同意 + RFC §4.3 / §6.2 |
| DEC-05 | MTS 日预测 = 前 30 天日均发运量（`Σshipped_qty / 30`，保留 2 位小数）；MTS 日毛需求 = `max(日预测, 当日在手订单未交量)`；MTO 预测权重严格为 0，毛需求只取在手订单；MTO 有效安全库存 = 0 | 用户同意 + RFC §4.3 / §6.1 |
| DEC-06 | 历史发运窗口 30 天（`2026-12-05` 至 `2027-01-03`），计划期 14 天（`2027-01-04` 至 `2027-01-17`）；GS-07 的 30 天影响预览使用同一份 30 天历史发运数据 | 用户同意 + RFC §9 / GS-07 |
| DEC-07 | 产出路径：规格与验收矩阵在 `docs/v2_p0/`；夹具在 `backend/tests/v2_golden/fixtures/`；Excel 在 `data/v2_golden/`；评审记录在 `docs/v2_p0/reviews/` | 用户同意 |
| DEC-08 | 所有数值均为合成夹具数据，日期、SKU、产线等字面量只存在于数据文件与文档，不得写入业务服务与求解器代码 | RFC §8 零硬编码红线 |
| DEC-09 | 时区统一 UTC+8；所有数量按基本计量单位（箱/千克/袋/套），不允许隐式单位换算 | RFC §4.1 |

## 2. 全局常量与日历

| 项 | 冻结值 | 说明 |
| :--- | :--- | :--- |
| `tenant_id` | `T_GD01` | 合成租户，所有 Doris/PG 行统一使用 |
| `factory_code` | `FAC01` | 唯一工厂 |
| 成品仓 `warehouse_code` | `WH-FG` | 成品出入库 |
| 原料仓 `warehouse_code` | `WH-RM` | 原料出入库 |
| 销售渠道 `channel_code` | `CH-DIST` | 仅 MTS 发货历史使用 |
| 历史发运窗口 | `2026-12-05` 至 `2027-01-03`，共 30 天 | `dwd_scm_shipment_daily` |
| 库存快照日 `snapshot_date` | `2027-01-03` | `dwd_scm_inventory_batch` / `dws_scm_inventory_available` |
| 计划期 `horizon` | `2027-01-04` 至 `2027-01-17`，共 14 天 | 含 2 个周日：`2027-01-10`、`2027-01-17` |
| 工作日 | 周一至周六为班次日，周日为休息日（班次工时 0） | 控制面 `SHIFTS_CALENDAR` |
| 日期时间格式 | 日期 `YYYY-MM-DD`；时间 `YYYY-MM-DD HH:MM:SS` | 字符串按 CSV 原文写入 |

说明：`2027-01-01` 为周五，据此 `2027-01-04` 为周一、`2027-01-10` 为周日、`2027-01-11` 为周一、`2027-01-17` 为周日。

## 3. 物料主数据（`dwd_scm_item_master`）

固定 10 个物料：6 个成品（4 个 MTS + 2 个 MTO）+ 4 个原料。所有行：`tenant_id=T_GD01`、`default_factory_code=FAC01`、`status=ACTIVE`、`updated_at=2026-12-01 00:00:00`。

| item_code | item_name | item_type | category_code | base_uom | shelf_life_days | min_order_qty | safety_stock_qty | abc_class | 业务角色 |
| :--- | :--- | :--- | :--- | :--- | ---: | ---: | ---: | :--- | :--- |
| `FG-MTS-01` | 常温原味酸奶 200g×12 | FG | YOGURT | 箱 | 21 | 20 | 120 | A | MTS 成品 |
| `FG-MTS-02` | 低温草莓酸奶 200g×12 | FG | YOGURT | 箱 | 14 | 15 | 80 | A | MTS 成品（GS-02 切换对象） |
| `FG-MTS-03` | 原味纯牛奶 250ml×24 | FG | MILK | 箱 | 30 | 10 | 150 | B | MTS 成品 |
| `FG-MTS-04` | 低脂高钙奶 250ml×24 | FG | MILK | 箱 | 30 | 25 | 100 | B | MTS 成品 |
| `FG-MTO-01` | 定制礼盒酸奶 180g×18 | FG | GIFT | 箱 | 21 | 30 | 0 | B | MTO 成品 |
| `FG-MTO-02` | 餐饮大桶酸奶 2kg×4 | FG | CATERING | 箱 | 14 | 20 | 0 | C | MTO 成品 |
| `RM-01` | 生牛乳 | RM | RAW-MILK | kg | 5 | 500 | 200 | A | 原料 |
| `RM-02` | 白砂糖 | RM | RAW-SUGAR | kg | 180 | 100 | 50 | C | 原料 |
| `RM-03` | 发酵菌种 | RM | RAW-CULTURE | 袋 | 90 | 50 | 20 | B | 原料 |
| `RM-04` | 复合包装包材 | RM | RAW-PACK | 套 | NULL | 500 | 200 | C | 原料 |

约束：

- `shelf_life_days=NULL` 仅用于非效期品 `RM-04`，其不参与临期判定。
- 本数据集的 `item_type` 只使用 `FG` 与 `RM`；DDL 允许的 `SFG`、`PKG` 不启用（避免两层 BOM，保持手算可复核）。
- `plan_mode` 不在本表：见 §5 控制面 `PLANNING_MODE` 载荷。默认模式为 `MTS`，`FG-MTO-01`、`FG-MTO-02` 通过 SKU 级覆写为 `MTO`。
- `safety_stock_qty` 为 0 的 MTO 成品在 MTO 模式下有效安全库存 = 0；若某 SKU 被切到 MTO（如 GS-02 的 `FG-MTS-02`），其有效安全库存强制 = 0。

## 4. BOM 与工艺路线（`dwd_scm_bom_routing`）

所有行：`tenant_id=T_GD01`、`factory_code=FAC01`、`bom_version=BOM-V1`、`effective_from=2026-12-01`、`effective_to=NULL`、`updated_at=2026-12-01 00:00:00`。

### 4.1 BOM 用量（`qty_per_parent` × `(1 + scrap_rate)` 为含损耗用量）

| parent_item_code | child_item_code | qty_per_parent | scrap_rate |
| :--- | :--- | ---: | ---: |
| `FG-MTS-01` | `RM-01` | 2.500000 | 0.0200 |
| `FG-MTS-01` | `RM-02` | 0.200000 | 0.0200 |
| `FG-MTS-01` | `RM-03` | 1.000000 | 0.0100 |
| `FG-MTS-01` | `RM-04` | 1.000000 | 0.0100 |
| `FG-MTS-02` | `RM-01` | 2.400000 | 0.0200 |
| `FG-MTS-02` | `RM-02` | 0.250000 | 0.0200 |
| `FG-MTS-02` | `RM-03` | 1.000000 | 0.0100 |
| `FG-MTS-02` | `RM-04` | 1.000000 | 0.0100 |
| `FG-MTS-03` | `RM-01` | 6.000000 | 0.0200 |
| `FG-MTS-03` | `RM-04` | 1.000000 | 0.0100 |
| `FG-MTS-04` | `RM-01` | 5.800000 | 0.0200 |
| `FG-MTS-04` | `RM-02` | 0.100000 | 0.0200 |
| `FG-MTS-04` | `RM-04` | 1.000000 | 0.0100 |
| `FG-MTO-01` | `RM-01` | 3.600000 | 0.0200 |
| `FG-MTO-01` | `RM-02` | 0.280000 | 0.0200 |
| `FG-MTO-01` | `RM-03` | 1.000000 | 0.0100 |
| `FG-MTO-01` | `RM-04` | 1.000000 | 0.0100 |
| `FG-MTO-02` | `RM-01` | 8.400000 | 0.0200 |
| `FG-MTO-02` | `RM-02` | 0.500000 | 0.0200 |
| `FG-MTO-02` | `RM-03` | 1.000000 | 0.0100 |
| `FG-MTO-02` | `RM-04` | 1.000000 | 0.0100 |

### 4.2 产线工艺路线（`is_primary`、`std_rate_per_hour`、`std_changeover_minutes`）

每条「父项 × 产线」路线在 `dwd_scm_bom_routing` 中按该父项的每个 BOM 子项各生成 1 行，`std_rate_per_hour` 与 `std_changeover_minutes` 在同一父项-产线内所有子项行上取相同值。

| parent_item_code | line_code | is_primary | std_rate_per_hour（箱/小时） | std_changeover_minutes |
| :--- | :--- | ---: | ---: | ---: |
| `FG-MTS-03` | `LN-01` | 1 | 20 | 45 |
| `FG-MTS-04` | `LN-01` | 1 | 20 | 60 |
| `FG-MTS-01` | `LN-02` | 1 | 24 | 30 |
| `FG-MTS-02` | `LN-02` | 1 | 20 | 45 |
| `FG-MTS-02` | `LN-03` | 0 | 15 | 90 |
| `FG-MTO-01` | `LN-03` | 1 | 20 | 30 |
| `FG-MTO-01` | `LN-02` | 0 | 16 | 60 |
| `FG-MTO-02` | `LN-03` | 1 | 20 | 40 |
| `FG-MTO-02` | `LN-02` | 0 | 15 | 60 |

行数自检：`FG-MTS-01` 1 路线×4 子项=4；`FG-MTS-02` 2×4=8；`FG-MTS-03` 1×2=2；`FG-MTS-04` 1×3=3；`FG-MTO-01` 2×4=8；`FG-MTO-02` 2×4=8；合计 **33 行**。

变更规则（本数据集的冻结约定）：

1. 换型按「产线 → 相邻工单」判定：每条产线在计划期内的第一张工单计 1 次换型（开机清洗），之后相邻工单 SKU 变化计 1 次换型，同 SKU 连续生产不计换型；换型时长取**新 SKU 在该产线**的 `std_changeover_minutes`。
2. 换型时长计入换型后首张工单所在日期的产能负荷；日产能负荷 = 当日全部工单加工工时 + 当日发生的换型工时之和。
3. 过敏原附加清洗时长不在本数据集中启用（DDL 缺列，见 §12 E-07），仅用 `std_changeover_minutes` 基准值。

## 5. 控制面夹具（PG `cfg_control_plane_versions`）与产能日历

### 5.1 控制面版本行

`cfg_control_plane_versions` 基线 4 行，均 `tenant_id=T_GD01`、`version_no=1`、`status=ACTIVE`、`effective_from=2026-12-01`、`created_by=golden_seed`、`approved_by=golden_seed`、`created_at=2026-12-01 00:00:00+08`、`activated_at=2026-12-01 00:00:00+08`、`change_summary='P0-3 golden dataset baseline'`。

| config_domain | payload_json 冻结内容 |
| :--- | :--- |
| `LINES` | `{"lines":[{"line_code":"LN-01","line_name":"常温纯奶线","line_type":"AMBIENT","status":"ACTIVE"},{"line_code":"LN-02","line_name":"低温酸奶线","line_type":"CHILLED","status":"ACTIVE"},{"line_code":"LN-03","line_name":"柔性定制线","line_type":"FLEX","status":"ACTIVE"}]}` |
| `SHIFTS_CALENDAR` | `{"week_pattern":[{"weekday":1,"shift_hours":8,"overtime_cap_hours":2},{"weekday":2,"shift_hours":8,"overtime_cap_hours":2},{"weekday":3,"shift_hours":8,"overtime_cap_hours":2},{"weekday":4,"shift_hours":8,"overtime_cap_hours":2},{"weekday":5,"shift_hours":8,"overtime_cap_hours":2},{"weekday":6,"shift_hours":8,"overtime_cap_hours":2},{"weekday":7,"shift_hours":0,"overtime_cap_hours":0}],"holidays":[],"maintenance_windows":[{"line_code":"LN-02","start":"2027-01-08 08:00:00","end":"2027-01-08 12:00:00","deduct_hours":2.0}]}` |
| `CONSTRAINTS_5M1E` | `{"oee_factor":{"LN-01":0.85,"LN-02":0.80,"LN-03":0.75},"near_expiry_ratio":0.3333,"near_expiry_rule":"remaining_days / shelf_life_days < near_expiry_ratio","fefo":true,"safety_stock_mode":"MTS_ONLY","changeover_first_order_counts":true}` |
| `PLANNING_MODE` | `{"default_plan_mode":"MTS","sku_overrides":{"FG-MTO-01":"MTO","FG-MTO-02":"MTO"}}` |

`weekday` 定义：1=周一 … 7=周日。

### 5.2 产线日可用产能宽表（`dws_scm_line_capacity_daily`，基线 42 行 = 14 天 × 3 产线）

派生公式（控制面同步到 DWS 的冻结口径，见 §12 E-04）：

- `planned_shift_hours` = 8.00（周一至周六）/ 0.00（周日）。
- `effective_hours = ROUND(planned_shift_hours × oee_factor[line_code], 2)`：`LN-01` 6.80、`LN-02` 6.40、`LN-03` 6.00（周日均为 0.00）。
- `overtime_cap_hours` = 2.00（周一至周六）/ 0.00（周日）。
- `downtime_deduct_hours` = 2.00（仅 `LN-02` 在 `2027-01-08` 的计划检修），其余 0.00。
- `net_available_hours = effective_hours − downtime_deduct_hours`（结果保留 2 位，周日 0.00；`LN-02 2027-01-08` = 4.40）。
- `control_plane_version='v1'`；`refreshed_at='2027-01-03 23:00:00'`；`tenant_id=T_GD01`；`factory_code=FAC01`。

`oee_factor` 只存在于控制面 `CONSTRAINTS_5M1E` 载荷中，不在 DWS 表中落列（DDL 缺口见 §12 E-04）。

## 6. 需求侧夹具

### 6.1 历史日发运（`dwd_scm_shipment_daily`，基线 120 行 = 4 个 MTS 成品 × 30 天）

仅 MTS 成品有发运历史；2 个 MTO 成品无任何发运行（预测权重 = 0）。每行：

- `tenant_id=T_GD01`、`factory_code=FAC01`、`warehouse_code=WH-FG`、`channel_code=CH-DIST`、`is_promo_flag=0`、`etl_loaded_at='2027-01-03 02:00:00'`。
- 30 天窗口内每一天一条，含周末（保证「日均 = 常量」，便于手算）。

| item_code | 每条 `shipped_qty` | 每条 `on_time_qty` | 30 天 `shipped_qty` 合计 | 30 天 `on_time_qty` 合计 | 日预测（=日均） |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `FG-MTS-01` | 20 | 18 | 600 | 540 | 20.00 |
| `FG-MTS-02` | 15 | 12 | 450 | 360 | 15.00 |
| `FG-MTS-03` | 40 | 40 | 1200 | 1200 | 40.00 |
| `FG-MTS-04` | 25 | 20 | 750 | 600 | 25.00 |

### 6.2 在手客户订单（`dwd_scm_sales_order`，基线 10 行）

公共字段：`tenant_id=T_GD01`、`factory_code=FAC01`、`warehouse_code=WH-FG`、`order_line_no=1`、`min_remain_shelf_ratio=0.6667`、`is_rush_order=0`、`updated_at='2027-01-02 18:00:00'`。

| order_no | customer_code | customer_tier | item_code | order_qty | shipped_qty | open_qty | due_date | priority_level | order_status | created_at |
| :--- | :--- | :--- | :--- | ---: | ---: | ---: | :--- | ---: | :--- | :--- |
| `SO-2601` | `CUST-KA-01` | KA | `FG-MTO-01` | 300 | 0 | 300 | 2027-01-08 | 1 | OPEN | 2026-12-28 09:00:00 |
| `SO-2602` | `CUST-A-02` | A | `FG-MTO-01` | 180 | 0 | 180 | 2027-01-12 | 2 | OPEN | 2026-12-29 10:00:00 |
| `SO-2603` | `CUST-KA-01` | KA | `FG-MTO-02` | 240 | 0 | 240 | 2027-01-07 | 1 | OPEN | 2026-12-26 09:00:00 |
| `SO-2604` | `CUST-B-03` | B | `FG-MTO-02` | 140 | 0 | 140 | 2027-01-14 | 3 | OPEN | 2026-12-30 11:00:00 |
| `SO-2605` | `CUST-A-02` | A | `FG-MTS-01` | 60 | 0 | 60 | 2027-01-06 | 2 | OPEN | 2026-12-29 14:00:00 |
| `SO-2606` | `CUST-B-03` | B | `FG-MTS-02` | 45 | 0 | 45 | 2027-01-09 | 3 | OPEN | 2026-12-30 15:00:00 |
| `SO-2607` | `CUST-KA-01` | KA | `FG-MTS-03` | 220 | 0 | 220 | 2027-01-05 | 1 | OPEN | 2026-12-22 09:00:00 |
| `SO-2608` | `CUST-C-04` | C | `FG-MTS-04` | 75 | 0 | 75 | 2027-01-13 | 4 | OPEN | 2026-12-27 16:00:00 |
| `SO-2609` | `CUST-B-03` | B | `FG-MTS-01` | 100 | 40 | 60 | 2027-01-11 | 3 | PARTIAL | 2026-12-21 09:00:00 |
| `SO-2610` | `CUST-A-02` | A | `FG-MTS-02` | 155 | 0 | 155 | 2027-01-15 | 2 | OPEN | 2026-12-31 09:00:00 |

客户代码固定 4 个：`CUST-KA-01`（KA）、`CUST-A-02`（A）、`CUST-B-03`（B）、`CUST-C-04`（C）。

## 7. 库存与供给夹具

### 7.1 成品批次库存（`dwd_scm_inventory_batch`，快照日 `2027-01-03`，仓 `WH-FG`）

公共字段：`tenant_id=T_GD01`、`snapshot_date=2027-01-03`、`warehouse_code=WH-FG`、`allocated_qty=0`、`updated_at='2027-01-03 20:00:00'`。

| batch_no | item_code | item_type | on_hand_qty | qc_status | mfg_date | expiry_date |
| :--- | :--- | :--- | ---: | :--- | :--- | :--- |
| `M01-A` | `FG-MTS-01` | FG | 160 | AVAILABLE | 2026-12-28 | 2027-01-18 |
| `M01-B` | `FG-MTS-01` | FG | 40 | AVAILABLE | 2026-12-19 | 2027-01-09 |
| `M01-C` | `FG-MTS-01` | FG | 30 | QUARANTINE | 2026-12-30 | 2027-01-20 |
| `M01-D` | `FG-MTS-01` | FG | 10 | REJECTED | 2026-12-31 | 2027-01-21 |
| `M02-A` | `FG-MTS-02` | FG | 80 | AVAILABLE | 2027-01-02 | 2027-01-16 |
| `M02-B` | `FG-MTS-02` | FG | 15 | EXPIRED | 2026-12-19 | 2027-01-02 |
| `M03-A` | `FG-MTS-03` | FG | 300 | AVAILABLE | 2027-01-01 | 2027-01-31 |
| `M04-A` | `FG-MTS-04` | FG | 100 | AVAILABLE | 2026-12-26 | 2027-01-25 |
| `MT01-A` | `FG-MTO-01` | FG | 60 | AVAILABLE | 2026-12-30 | 2027-01-20 |

`FG-MTO-02` 无库存批次（可用库存按 0 处理，`dws_scm_inventory_available` 不生成该 SKU 行）。

### 7.2 原料批次库存（`dwd_scm_inventory_batch`，快照日 `2027-01-03`，仓 `WH-RM`）

由 Worker-A 在 S2 按以下约束生成并在 `fixtures/README.md` 列出逐行明细：

1. 4 个原料 `RM-01`…`RM-04` 均至少有 1 个 `AVAILABLE` 批次：`RM-02`、`RM-03`、`RM-04` 的在库批次效期覆盖计划期；`RM-01` 在库批次效期覆盖至 `2027-01-08` 前后，其后需求由计划期内到货的在途批次接续覆盖。
2. 全部批次 `allocated_qty=0`。
3. 预留 GS-05 指定批次：`batch_no=B-RM01-2606`、`item_code=RM-01`、`item_type=RM`、`on_hand_qty=600`、`qc_status=AVAILABLE`、`mfg_date=2027-01-01`、`expiry_date=2027-01-06`、`updated_at='2027-01-03 20:00:00'`。基线快照下该批次可用；GS-05 事件后该批次转 `REJECTED`，可用量减少 600 kg。
4. 原料可用库存 `usable_available_qty`（汇总口径见 §8.1）须使基线 14 天全部工单 **100% 齐套**；若扣除 `B-RM01-2606` 的 600 kg 后，必须至少出现 1 张被阻塞工单（保证 GS-05 有缺口可重排）。
5. 为使在途口径被真实使用：`dwd_scm_supply_in_transit` 至少包含 4 条 `PO`、`target_warehouse_code=WH-RM`、`supply_status=IN_TRANSIT` 的在途行（每个原料 ≥1 条），且基线齐套**必须依赖**其中至少 1 条在计划期内到货的在途（即去掉全部在途则原料短缺）。`eta_date` 必须落在计划期内且早于对应需求日；`supply_doc_no` 形如 `PO-2601`、`supply_line_no=1`、`supplier_code` 形如 `SUP-01`；`updated_at='2027-01-03 20:00:00'`。
6. 原料安全库存按 §3 表中的 `safety_stock_qty`，`net_available` 校验时以「在库可用 + 在途」覆盖需求与安全库存（原料不排产，只做齐套校验）。

### 7.3 统一库存可用宽表（`dws_scm_inventory_available`，基线 9 行）

按 `(warehouse_code, item_code)` 对 `dwd_scm_inventory_batch` 聚合（快照日 `2027-01-03`，`refreshed_at='2027-01-03 23:00:00'`）：

- 临期判定：`remaining_days = expiry_date − snapshot_date`（天）；若 `remaining_days / shelf_life_days < 1/3`（即 `remaining_days × 3 < shelf_life_days`，严格小于三分之一）→ `near_expiry_qty`；`shelf_life_days IS NULL` 不判临期。
- `qc_status <> 'AVAILABLE'`（`QUARANTINE`、`REJECTED`、`EXPIRED`）→ 计入 `qc_blocked_qty`。
- `qc_status = 'AVAILABLE'` 且非临期 → 计入 `usable_available_qty`（本数据集 `allocated_qty` 恒为 0，故等于 `on_hand_qty`）。
- `total_on_hand_qty = usable_available_qty + near_expiry_qty + qc_blocked_qty`（逐行守恒，误差 0.00）。
- `in_transit_7d_qty` = 该 `item_code` 在 `dwd_scm_supply_in_transit` 中 `supply_status IN ('IN_TRANSIT','DELAYED')` 且 `snapshot_date < eta_date <= snapshot_date + 7 天`（即 `2027-01-04` 至 `2027-01-10`）的 `in_transit_qty` 合计；无则为 0。
- 成品 `item_type=FG`，原料 `item_type=RM`。

成品汇总结果（由 §7.1 逐行算出，须完全一致）：

| item_code | total_on_hand_qty | usable_available_qty | qc_blocked_qty | near_expiry_qty |
| :--- | ---: | ---: | ---: | ---: |
| `FG-MTS-01` | 240 | 160 | 40 | 40 |
| `FG-MTS-02` | 95 | 80 | 15 | 0 |
| `FG-MTS-03` | 300 | 300 | 0 | 0 |
| `FG-MTS-04` | 100 | 100 | 0 | 0 |
| `FG-MTO-01` | 60 | 60 | 0 | 0 |

校验示例：`M01-B` 剩余 6 天，6×3=18 < 21 → 临期 40；`M02-B` 为 `EXPIRED`（`qc_blocked_qty=15`）；`MT01-A` 剩余 17 天，17×3=51 ≥ 21 → 可用 60。

### 7.4 异常事件基线

基线 `dwd_scm_exception_event` 为 0 行（仅表头）。GS-03/04/05 的事件行作为场景覆盖层放在 `fixtures/gs/` 下，不混入基线。

## 8. 确定性计算口径与公式

所有计算使用十进制定点数，舍入规则 `ROUND_HALF_UP`：

- 数量（箱、kg、袋、套）保留 4 位小数存储；手算展示保留 2 位（仅展示舍入，不参与后续累计）。
- 工时（小时）中间量与结果均先算到 4 位小数，最终展示保留 2 位；所有校验以 4 位小数为准。
- 比率保留 4 位小数，百分比展示保留 2 位小数。

### 8.1 可用库存与临期（冻结）

见 §7.3。`usable_available_qty` 是净需求引擎与齐套校验唯一承认的现货口径；`QUARANTINE / REJECTED / EXPIRED` 与临期库存一律不得分配。

### 8.2 需求与净需求（按 SKU × 日滚动）

对计划期内每一 SKU `i`、每一天 `t`（`t=1..14` 对应 `2027-01-04`..`2027-01-17`）：

1. **预测日需求** `F(i,t)`：
   - 若 `plan_mode(i)=MTS`：`F(i,t) = ROUND(Σ_{30天历史} shipped_qty(i) / 30, 2)`；本数据集等于 §6.1 日预测常量。
   - 若 `plan_mode(i)=MTO`：`F(i,t) = 0`。
2. **当日在手订单未交量** `O(i,t) = Σ open_qty`，条件 `item_code=i`、`due_date=t`、`order_status IN ('OPEN','PARTIAL')`、`open_qty>0`。
3. **日毛需求** `G(i,t)`：
   - MTS：`G(i,t) = max(F(i,t), O(i,t))`；
   - MTO：`G(i,t) = O(i,t)`。
4. **期初可用** `A(i,0) = usable_available_qty(i)`（§7.3；无行则为 0）。
5. **当日在途到货** `T(i,t) = Σ in_transit_qty`，条件 `item_code=i`、`eta_date=t`、`supply_status IN ('IN_TRANSIT','DELAYED')`、`in_transit_qty>0`。
6. **有效安全库存** `SS(i)`：MTS 取 `dwd_scm_item_master.safety_stock_qty`；MTO 强制为 0。原料不参与排产净需求。
7. **日净需求** `NR(i,t) = max(0, G(i,t) + SS(i) − (A(i,t−1) + T(i,t)))`。
8. **日计划产出** `P(i,t)`：由求解器/真值排程确定，允许由提前生产（预排）调整，但必须满足：
   - 数量守恒：`A(i,t) = A(i,t−1) + T(i,t) + P(i,t) − G(i,t)`；
   - 库存下限：`A(i,t) ≥ SS(i)`（MTO 为 `≥ 0`）；
   - 任意单张工单数量 `≥ min_order_qty`（不要求整数倍批量，DDL 无批量字段）；
   - 同日完工视同当日可用（简化假设，见 §14 A-02）。

### 8.3 产能与换型

- 单张工单加工工时：`run_hours = plan_qty / std_rate_per_hour`（4 位小数中间量，最终展示 2 位）。
- 换型工时：`co_hours = std_changeover_minutes / 60`。
- 每条产线每日：`load_hours(line, date) = Σ run_hours(当日该线工单) + Σ co_hours(当日该线换型)`。
- 基线常规排产约束：`load_hours(line, date) ≤ net_available_hours(line, date)`；**不使用加班**。
- 方案 A/C 允许加班：`load_hours ≤ net_available_hours + overtime_used`，其中 `0 ≤ overtime_used ≤ overtime_cap_hours`；方案 B 不使用加班（`overtime_used = 0`）。
- 停机异常覆盖：停机窗口内的产线-日期 `net_available_hours` 置 `0.00`，且该窗口内不得排任何工单（即该线该日 `P=0`，加班也不可用）。
- 替代产线：仅可使用 `dwd_scm_bom_routing` 中存在该父项且 `is_primary=0` 的路线，节拍与换型时间取该路线值。

### 8.4 KPI（冻结，对标 RFC §4.3 / §6.2）

对计划期 14 天，成品（`FG`）口径：

1. **库存天数** `inventory_dos_days`：
   - 单 SKU：`A(i,14) ÷ (Σ_{t=1..14} G(i,t) / 14)`，保留 2 位小数；分母为 0 记 `NULL`。
   - 工厂汇总：`Σ_FG A(i,14) ÷ (Σ_FG Σ_t G(i,t) / 14)`，保留 2 位小数。
2. **订单满足率** `otif_rate`：`Σ 按期足量交付数量 ÷ Σ 到期应交付数量`，保留 4 位小数（展示为百分比 2 位）。分母为计划期内 `due_date` 落在 `[2027-01-04, 2027-01-17]` 的所有非取消订单行 `open_qty` 合计（基线 10 行）。
   - 订单行判定：该行在 `due_date` 当日结束前，已被归属的合格产出数量 `≥ open_qty` → 分子计 `open_qty`，否则计 0（不部分计分）。
   - 归属规则：MTO 工单必须绑定具体 `order_no`（需求量按 `due_date` 升序、`priority_level` 升序、`order_no` 升序分配）；MTS 订单优先于同 SKU 预测需求，在 `due_date` 前（含当日）从累计可用产出中扣减安全库存后满足。
3. **变动工单数 / 换型次数 / 换型耗时 / 加班工时 / 缺口数**：
   - `changed_work_orders` = 相对基线方案新增、删除或数量/产线/日期发生变化的工单数；
   - `changeover_count` = 计划期内该方案全部产线发生的换型次数（口径 §4.2 第 1 条）；
   - `changeover_minutes` = 所有换型 `std_changeover_minutes` 之和（分钟）；
   - `overtime_hours` = `Σ overtime_used`（小时）；
   - `shortage_qty` = `Σ max(0, 到期应交付数量 − 按期交付数量)`（箱）。
4. **利润列**：`profit_amount_nullable` 恒 `NULL`，展示文案「待接驾驶舱统一口径」，不参与任何排序或评分。

口径衔接说明：§8.4 第 2 条的 `otif_rate` 是**计划期排产口径**（按订单行归属判定）；GS-07 字典试算使用的是**近 30 天历史发运口径**（`dwd_scm_shipment_daily` 的 `on_time_qty / shipped_qty`，按数量加权）。两者业务含义同为「订单满足率」，但数据源与时间窗不同，S3 工作簿中分列表展示，不得混用。

### 8.5 标准可执行工单包（期望输出结构，对标 RFC §6.3）

P0-3 仅冻结工单包 JSON 字段契约（用于 S4 expected 与 P2 断言）：

`work_order_no`、`plan_version_id`、`factory_code`、`line_code`、`sku_code`、`plan_qty`、`base_uom`、`plan_start_time`、`plan_end_time`（UTC+8，ISO 8601 带 `+08:00`）、`linked_sales_orders`（数组：`order_no`、`order_line_no`、`qty`）、`kitting_material_allocations`（数组：`item_code`、`batch_no`、`qty`）、`changeover_minutes`、`applied_experience_ids`（数组）。

## 9. 三类异常与三套方案参数化

### 9.1 方案目标（冻结定义）

| 方案 | 名称 | 目标（按优先级排序） | 允许手段 | 硬约束 |
| :--- | :--- | :--- | :--- | :--- |
| A | 保交期 | ① 最大化 KA/A 客户按期足量交付数量；② 最大化全部订单按期足量交付数量；③ 最小化加班 | 加班（≤`overtime_cap_hours`）、替代产线、增加换型 | 不超产能（含加班）、库存 ≥ 安全库存、质量/效期红线、MTO 订单可追溯 |
| B | 控成本换型 | ① 最小化换型次数；② 最小化换型总分钟；③ 最小化加班（=0）；④ 在 KA 订单按期前提下，允许按 A → B → C 客户等级从低到高延期非 KA 订单 | 合并同 SKU 连续生产、减少换型、不使用加班、可延期非 KA 订单 | 不使用加班；KA 订单必须按期；其余硬约束同上 |
| C | 平衡推荐 | ① KA/A 订单按期；② 加班 = 0；③ 换型次数 ≤ 基线方案；④ 在此基础上尽可能多交付 B/C 订单（按到期日升序、priority_level 升序） | 预排与替代产线组合，不用加班 | 同 A |

排序/并列裁决（保证确定性）：当多个方案目标值并列时，按 `sku_code` 升序、`line_code` 升序、`calendar_date` 升序取字典序最小者。

### 9.2 场景覆盖层（GS-03/04/05）

覆盖层仅叠加在基线夹具之上，不改基线本身；每个 GS 场景单独重放：

| 场景 | 覆盖层内容 |
| :--- | :--- |
| GS-03 紧急插单 | 新增 `dwd_scm_exception_event` 1 行：`event_id=EV-GS03-001`、`event_type=RUSH_ORDER`、`event_time=2027-01-04 09:00:00`、`factory_code=FAC01`、`item_code=FG-MTS-01`、`batch_or_order_no=SO-2611`、`affected_qty=120`、`source_channel=MANUAL_VOICE`、`raw_description='KA客户临时追加FG-MTS-01 120箱，要求1月6日交货，最高优先级'`、`etl_loaded_at=2027-01-04 09:00:05`。同时覆盖新增订单行：`SO-2611` 行 1、`CUST-KA-01`/KA、`FG-MTS-01`、`order_qty=120`、`shipped_qty=0`、`open_qty=120`、`due_date=2027-01-06`、`is_rush_order=1`、`priority_level=1`、`order_status=OPEN`、`created_at=2027-01-04 09:00:00`。 |
| GS-04 产线停机 | 新增事件 1 行：`event_id=EV-GS04-001`、`event_type=LINE_OUTAGE`、`event_time=2027-01-07 06:00:00`、`factory_code=FAC01`、`line_code=LN-02`、`affected_qty=NULL`、`outage_start_time=2027-01-07 00:00:00`、`outage_end_time=2027-01-08 23:59:59`、`source_channel=MES`、`raw_description='LN-02低温酸奶线配电故障，预计停机2天'`、`etl_loaded_at=2027-01-07 06:00:05`。覆盖产能：`LN-02` 在 `2027-01-07`、`2027-01-08` 的 `net_available_hours=0.00`、`downtime_deduct_hours=effective_hours`（含 01-08 已扣计划检修，不重复扣）。 |
| GS-05 来料质检不合格 | 新增事件 1 行：`event_id=EV-GS05-001`、`event_type=RM_QC_REJECT`、`event_time=2027-01-04 10:00:00`、`factory_code=FAC01`、`item_code=RM-01`、`batch_or_order_no=B-RM01-2606`、`affected_qty=600`、`source_channel=QMS`、`raw_description='来料检验不合格，生牛乳批次B-RM01-2606整批退回'`、`etl_loaded_at=2027-01-04 10:00:05`。覆盖库存：`B-RM01-2606` 的 `qc_status` 由 `AVAILABLE` 改为 `REJECTED`，原料 `RM-01` 的 `usable_available_qty` 减少 600 kg、`qc_blocked_qty` 增加 600 kg、`total_on_hand_qty` 不变。 |

## 10. GS-01–GS-07 黄金验收场景概要设计

> 精确预期数值在 S3 手算真值表锁定后，由 S4 写入 `expected/GS-0X.json`；本表冻结每个 GS 的输入、断言方向与 RFC 追溯。

| 编号 | 场景名称 | 基准/覆盖层 | 预计机器断言（≥3 条，数值精确，S4 固化） | RFC 追溯 |
| :--- | :--- | :--- | :--- | :--- |
| GS-01 | 标准 MTS 旺季提前备库 | 基线（`PLANNING_MODE` v1：4 个 MTS + 2 个 MTO） | ① 4 个 MTS 成品日预测分别 = 20/15/40/25，可用库存 = 160/80/300/100，与手算一致；② 14 天逐 SKU 逐日库存守恒误差 = 0.00；③ 每条产线每日 `load_hours ≤ net_available_hours`，基线 `overtime_hours=0`；④ 全部 10 张订单 `otif_rate=100%`；⑤ 全部工单数量 ≥ 对应 `min_order_qty` | §6.1、§9、§11.1 |
| GS-02 | 纯 MTO 急单排产切换 | 覆盖 `PLANNING_MODE` v2（`effective_from=2027-01-04`，`version_no=2`，`sku_overrides` 增加 `FG-MTS-02→MTO`） | ① `FG-MTS-02` 预测权重 = 0，30 天发运不进入任何工单需求；② `FG-MTS-02` 计划期毛需求合计 = 200（SO-2606 45 + SO-2610 155），有效安全库存 = 0；③ 期初 80 扣减后，计划产出合计 = 120 箱，且 120 箱 100% 绑定到真实订单行；④ 相对基线方案，`FG-MTS-02` 不再有预测驱动工单 | §6.1、§11.1、§9 |
| GS-03 | 大客户紧急插单（异常①） | GS-03 覆盖层（RUSH_ORDER 120 箱 due 2027-01-06） | ① 解析后的标准事件字段与覆盖层完全一致（`event_type=RUSH_ORDER`、`item_code=FG-MTS-01`、`affected_qty=120`、`batch_or_order_no=SO-2611`）；② 产出 A/B/C 三套可行方案，均满足全部硬约束；③ 三套方案 KPI 至少 1 项不同：A 的 `otif_rate` ≥ B 的 `otif_rate`，B 的 `changeover_count` ≤ A 的 `changeover_count`，B 的 `overtime_hours=0`；④ 三方案各自具备四段式简报四要素（改动/前后变化/影响/原因）；⑤ 方案 A 中 `SO-2611` 在 2027-01-06 或之前足量交付 | §6.2、§9 GS-03、§11.1 |
| GS-04 | 产线突发停电/故障（异常②） | GS-04 覆盖层（`LN-02` 2027-01-07、01-08 停机） | ① `LN-02` 在 `2027-01-07`、`2027-01-08` 的计划产出与负荷均 = 0.00（停机窗口强制为 0）；② 受影响工单中，符合替代路线的在产线 `LN-02`/`LN-03` 之间重分配（仅允许 `is_primary=1` 或 `is_primary=0` 已注册路线），其余顺延且不侵犯安全库存；③ 三套方案均满足逐日库存守恒误差 = 0.00、产能约束、质量效期红线；④ 三方案 KPI 不全相同并各附四段式简报 | §6.2、§9 GS-04、§11.1 |
| GS-05 | 来料质检不合格（异常③） | GS-05 覆盖层（`B-RM01-2606` 600 kg 转 `REJECTED`） | ① `B-RM01-2606` 的 `qc_status=REJECTED`，该批次可用分配量 = 0；② `RM-01` 的 `usable_available_qty` 在场景下减少 600 kg，`qc_blocked_qty` 增加 600 kg，`total_on_hand_qty` 不变；③ 精准识别被阻塞工单清单（缺料数量 = 受影响工单对 `RM-01` 的含损耗需求 − 剩余可用/在途），非空；④ 三套重排方案均满足硬约束，且 NG 批次在 `kitting_material_allocations` 中出现次数 = 0 | §6.1、§6.2、§9 GS-05、§11.1 |
| GS-06 | AI 经验沉淀与下次生效闭环 | GS-06 覆盖层：在 GS-04 场景方案评估后，对方案 B 点击「否决」并录入口语「A客户订单永不顺延」→ 编译为经验规则 `EXP-GS06-R01`，确认 `ACTIVE` 后重跑 GS-04 | ① 规则结构化字段：`constraint_strength=HARD`、`priority_weight=90`、`scope_json` 含 `factory_code=FAC01` 与 `customer_codes=["CUST-A-02"]`、`compiled_dsl_json` 含 `NO_DEFER_BY_CUSTOMER` 与 `max_delay_days=0`；② 规则与现有规则冲突预检结果 `PASSED`；③ 重跑前（GS-04 方案 B）至少有 1 张 `CUST-A-02` 订单行未按期足量交付，重跑后 `CUST-A-02` 的订单行（SO-2602、SO-2605、SO-2610）100% 按期足量交付；④ 方案四段式简报的「为什么这么改动」中明确出现 `EXP-GS06-R01`；⑤ 规则 `hit_count` 由 0 变为 1 | §6.4、§9 GS-06 |
| GS-07 | 数据字典公式版本变更试算 | 基线字典 `otif_rate` v1 `ACTIVE` + 候选 v2 `DRAFT`（不生效） | ① v1 公式在 30 天历史（`2026-12-05`–`2027-01-03`）上算出 `otif_rate=0.9000`；② v2 公式（按物料等权平均）算出 `0.8750`，预览差异 = `-0.0250`（-2.50 个百分点），逐物料值 0.9000/0.8000/1.0000/0.8000；③ 修改为 v2 草稿后，历史确认快照（快照日 `2027-01-03`）的 `otif_rate` 仍为 `0.9000`（严格不变）；④ v2 处于 `DRAFT` 时不得被主屏读取为生效口径 | §5.2、§9 GS-07、ADR-05 |

GS-06 经验规则夹具字段（PG `ai_experience_rules` 行，S2 提供草案，S4 在场景中确认生效；**P0-3-Final 按 ADR-04 补充默认 SOFT 规则**）：

- `rule_code='EXP-GS06-R01'`、`title_zh='A客户订单永不顺延（人工显式升格 HARD 特例）'`、`raw_nl_text='A 客户的订单永远不能往后顺延，必须按期交货。'`（该规则仅作为**人工显式升格为 HARD 的特例**，不是默认规则强度）
- `constraint_strength='HARD'`、`priority_weight=90`
- `scope_json={"factory_code":"FAC01","customer_codes":["CUST-A-02"]}`
- `compiled_dsl_json={"type":"NO_DEFER_BY_CUSTOMER","customer_code":"CUST-A-02","max_delay_days":0}`
- `conflict_check_status='PASSED'`、`conflict_detail_json={"manual_escalation":true,"note":"人工显式升格 HARD 特例；默认规则强度为 SOFT"}`、`status='DRAFT'`、`source_exception_id='EV-GS04-001'`、`hit_count=0`、`created_by='planner_li'`、`approved_by=NULL`
- 默认软约束 `rule_code='EXP-DEFAULT-SOFT-01'`、`title_zh='同品类优先连产（默认软约束）'`、`constraint_strength='SOFT'`、`priority_weight=40`、`status='ACTIVE'`、`scope_json={"factory_code":"FAC01"}`、`compiled_dsl_json={"type":"PREFER_CONSECUTIVE_SAME_CATEGORY","group_by":"category_code","soft_penalty_weight":40,"allow_violation":true}`、`conflict_check_status='PASSED'`、`conflict_detail_json={"checked_against":["EXP-GS06-R01"],"result":"NO_CONFLICT","note":"默认软约束，可被硬约束与交期优先目标覆盖"}`

GS-07 数据字典夹具（PG `cfg_business_dictionary` 必含条目）：

| term_code | display_name_zh | term_category | 版本/状态 | formula_expression（可读算式） | formula_inputs_json 关键内容 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `usable_available_qty` | 可用库存 | TERM | v1/ACTIVE | NULL | `{"data_source_view":"dws_scm_inventory_available","fields":["usable_available_qty"]}` |
| `net_requirement_qty` | 净需求 | TERM | v1/ACTIVE | `max(0, gross_requirement + safety_stock - (opening_available + in_transit_arriving))` | `{"data_source_view":"v_sem_net_requirement_input","fields":["open_order_qty","usable_available_qty","eta_in_transit_qty","safety_stock_qty"]}` |
| `inventory_dos_days` | 库存天数 | KPI | v1/ACTIVE | `ending_usable_qty / avg_daily_gross_requirement` | `{"data_source_view":"v_sem_kpi_comparison_base","fields":["total_open_qty","inventory_dos_days"]}` |
| `otif_rate` | 订单满足率 | KPI | v1/ACTIVE | `SUM(on_time_qty) / SUM(shipped_qty)`（近 30 天） | `{"data_source_view":"dwd_scm_shipment_daily","fields":["on_time_qty","shipped_qty","ship_date"]}` |
| `otif_rate` | 订单满足率 | KPI | v2/DRAFT | `AVG_over_item(SUM(on_time_qty) / SUM(shipped_qty))`（近 30 天，按物料等权） | `{"data_source_view":"dwd_scm_shipment_daily","fields":["on_time_qty","shipped_qty","ship_date","item_code"],"preview":{"old_value":"0.9000","new_value":"0.8750","delta":"-0.0250"}}` |
| `profit_amount_nullable` | 利润变动 | KPI | v1/ACTIVE | NULL | `{"data_source_view":"v_sem_kpi_comparison_base","fields":["profit_amount_nullable"],"note":"一期固定为空，待接驾驶舱统一口径"}` |

每个字典条目的 `plain_explanation_zh` 必须使用工厂计划员能听懂的白话（禁用晦涩术语），由 Worker-A 在 S2 填入逐条文案并在 S2 报告中展示。

## 11. S2 基线夹具清单与钩子约束

### 11.1 文件清单（Worker-A 独占写入）

| 文件 | 行数（基线） | 说明 |
| :--- | ---: | :--- |
| `backend/tests/v2_golden/fixtures/dwd_scm_item_master.csv` | 10 | 列顺序按 DDL |
| `backend/tests/v2_golden/fixtures/dwd_scm_bom_routing.csv` | 33 | 工艺路线与 BOM 展开 |
| `backend/tests/v2_golden/fixtures/dwd_scm_sales_order.csv` | 10 | 在手与部分交付订单 |
| `backend/tests/v2_golden/fixtures/dwd_scm_shipment_daily.csv` | 120 | 4 个 MTS × 30 天 |
| `backend/tests/v2_golden/fixtures/dwd_scm_inventory_batch.csv` | ≥13 | 9 个成品批次 + 原料批次（≥4） |
| `backend/tests/v2_golden/fixtures/dwd_scm_supply_in_transit.csv` | ≥4 | 每个原料 ≥1 条在途 |
| `backend/tests/v2_golden/fixtures/dwd_scm_exception_event.csv` | 0（仅表头） | 场景覆盖层另行存放 |
| `backend/tests/v2_golden/fixtures/dws_scm_inventory_available.csv` | 9 | 5 个成品 + 4 个原料聚合行 |
| `backend/tests/v2_golden/fixtures/dws_scm_line_capacity_daily.csv` | 42 | 14 天 × 3 产线 |
| `backend/tests/v2_golden/fixtures/pg_cfg_control_plane_versions.json` | 4 | 4 个配置域基线 v1 |
| `backend/tests/v2_golden/fixtures/pg_cfg_business_dictionary.json` | ≥6 | 含 GS-07 的 v1/v2 |
| `backend/tests/v2_golden/fixtures/pg_ai_experience_rules.json` | 2 | GS-06 人工显式升格 HARD 特例草案 + `EXP-DEFAULT-SOFT-01` 默认 SOFT 软约束（ACTIVE） |
| `backend/tests/v2_golden/fixtures/manifest.json` | — | 行数、sha256、生成时间、规格版本 |
| `backend/tests/v2_golden/fixtures/README.md` | — | 原料批次逐行明细、在途逐行明细与夹具假设说明 |
| `backend/tests/v2_golden/fixtures/gs/` | 6 文件 | 仅 GS-03/04/05 异常事件覆盖层 CSV + overlay JSON（P0-3-Final） |
| `backend/tests/v2_golden/expected/GS-01.json` … `GS-07.json` | 7 | 7 大黄金场景精简机器断言（P0-3-Final） |
| `backend/tests/v2_golden/verify_golden_kit.py` | — | 一键校验器（P0-3-Final） |

### 11.2 钩子约束（S2 验收）

1. 每个 Doris CSV 的表头与 `infra/doris/doris_v2_init_ddl.sql` 中对应表的列名、顺序 100% 一致。
2. 主键/唯一键无重复；`tenant_id` 全部等于 `T_GD01`；非法枚举值命中 = 0。
3. 外键与引用完整性：每个 `item_code` 存在于物料主档；每个 `line_code` 存在于 LINES 载荷；`bom_routing` 引用的父项与子项均存在；`sales_order` 客户属于 4 个固定客户；`supply_in_transit` 的目标仓存在。
4. `dws_scm_inventory_available` 每行满足 `total = usable + qc_blocked + near_expiry`，且与 `dwd_scm_inventory_batch` 重算结果差 = 0。
5. `dws_scm_line_capacity_daily` 每行满足 `net = ROUND(planned_shift_hours × oee_factor, 2) − downtime_deduct_hours`（周日为 0），42 行齐全。
6. 基线原料可用库存 + 在途必须使基线全部工单 100% 齐套；S2 校验器扣掉 `B-RM01-2606` 的 600 kg 后必须算出**至少 1 张阻塞工单**（非空清单）；同时至少 1 条在途行必须是基线齐套所必需（去掉该行即出现原料短缺）。

## 12. 字段映射与 DDL 勘误清单（不修改 DDL）

| 编号 | RFC 条款 | 差异描述 | P0-3 处理方式（不改 DDL） | 建议后续动作 |
| :--- | :--- | :--- | :--- | :--- |
| E-01 | §4.2、§4.3、§6.1、GS-05 | `qc_status` RFC 写 `OK/HOLD/NG`，Doris DDL 为 `AVAILABLE/QUARANTINE/REJECTED/EXPIRED`；DWS 列名 RFC 为 `available_qty/qc_hold_qty/qc_ng_qty`，DDL 为 `usable_available_qty/qc_blocked_qty` | 物理枚举与列名按 DDL；业务统一写「非 AVAILABLE 不计可用库存」；GS-05 断言 `REJECTED` 批次可用量 = 0 | P1 视正式数仓约定决定是否换算；接口层可加业务别名 |
| E-02 | §4.2、§4.3、§6.1、GS-02 | RFC 要求 `dwd_scm_item_master.plan_mode` 与 `v_sem_net_requirement_input.plan_mode`，Doris DDL 均无该列 | `plan_mode` 存于 PG 控制面 `PLANNING_MODE` 载荷，由 SCM 层读取；P0-3 按控制面口径计算 | P1/P2 在视图或数仓中补齐 `plan_mode` 供跨库口径一致 |
| E-03 | §4.2、GS-03/04/05 | 异常类型 RFC 写 `RUSH_ORDER/LINE_DOWN/QC_REJECT`，Doris DDL 与 PG `trigger_type` 为 `RUSH_ORDER/LINE_OUTAGE/RM_QC_REJECT` | 以 DDL 枚举为准，采用 `LINE_OUTAGE`、`RM_QC_REJECT` | 修订 RFC 文本别名 |
| E-04 | §4.3 | RFC 产能有 `oee_factor`、`effective_capacity_hours`、`planned_downtime_hours`；DWS DDL 无 `oee_factor`、列名 `planned_shift_hours/overtime_cap_hours/downtime_deduct_hours/net_available_hours` | `oee_factor` 存控制面 `CONSTRAINTS_5M1E`；DWS `net_available_hours = ROUND(planned_shift_hours × oee_factor, 2) − downtime_deduct_hours`，由 S2 按公式派生并校验 | P1 同步任务实现同一公式；可选补 `oee_factor` 列 |
| E-05 | §4.3、§6.1 | `v_sem_net_requirement_input` 未输出 `plan_mode`、无预测列、无 `factory_code`；在途仅在 `o.due_date = t.eta_date` 时被关联；`latest_inv` 取租户级最新快照而非工厂级 | P0-3 真值按 RFC 口径：预测来自 §6.1、在途按 `eta_date` 归属、`plan_mode` 来自控制面；**仅校验 DWS/DWD 表**，不把当前视图当完备口径 | P1/P2 修订视图：补 `plan_mode`、预测、工厂列，改为按 `eta_date` 归属 |
| E-06 | §4.3、§6.2、§9 | `v_sem_kpi_comparison_base` 无 `inventory_dos_days`、`otif_rate` 两个计算指标列，RFC 也未给公式 | 冻结公式见 §8.4，S3 工作簿按公式手算；`profit_amount_nullable` 按 DDL 置空 | P2 补视图/语义层计算列 |
| E-07 | §4.2、§5.1、§6.2 | `dwd_scm_bom_routing` 无 `changeover_group`、`allergen_tag` 列，只有 `std_changeover_minutes` | 仅使用 `std_changeover_minutes` 作为换型时长；不启用过敏原附加清洗；方案 B 以 `changeover_count` / 换型分钟数衡量成本 | 工艺规划升级时补列并在 5M1E 配置中启用 |
| E-08 | §4.2 | RFC 物料主档列 `unit_price`、`safety_stock_days`；DDL 无 `unit_price`，安全库存为 `safety_stock_qty`（数量而非天数） | 以 `safety_stock_qty` 作安全库存；不使用价格/利润；`safety_stock_days` 不启用 | 若接驾驶舱利润再评估价格落数 |
| E-09 | §4.2 | 订单行号 RFC 写 `line_no`，DDL 为 `order_line_no`；RFC `sku_code`/`is_urgent`，DDL `item_code`/`is_rush_order`；RFC §4.1 说订单流水用 Duplicate Key，DDL 为 Unique Key；DDL 另有 `open_qty`、`priority_level`、`min_remain_shelf_ratio` | 夹具列名按 DDL；以 `open_qty` 为未交量；订单行主键去重按 Unique Key 处理 | 后续修订 RFC 字段别名表 |
| E-10 | §4.2 | 发运表 RFC `biz_date`/`sku_code`，DDL `ship_date`/`item_code`，键含 `warehouse_code`，多 `on_time_qty`、`is_promo_flag` | 夹具按 DDL；`channel_code=CH-DIST`；`on_time_qty` 同时服务 GS-07 | 修订 RFC 别名 |
| E-11 | §4.2 | 库存表 RFC 键含 `(tenant_id, factory_code, wh_code, item_code, batch_no)`、`locked_qty`、`expire_date`；DDL 键含 `snapshot_date`/`warehouse_code`、无 `factory_code`、有 `allocated_qty`/`expiry_date` | 夹具按 DDL；单工厂数据集不改；`allocated_qty` 恒 0 | 多工厂时通过仓库与工厂映射补齐 |
| E-12 | §4.2 | 在途表 RFC `doc_no`/`factory_code`，DDL `supply_doc_no`+`supply_line_no`/`target_warehouse_code`，无 `factory_code` | 夹具按 DDL；仓 `WH-RM`；在途归属工厂由 `target_warehouse_code` 映射 | 同 E-11 |
| E-13 | §4.2 | BOM 表 RFC `parent_item`/`bom_ver`/`child_item`/`usage_per_unit`，DDL `parent_item_code`/`bom_version`/`child_item_code`/`qty_per_parent` | 夹具按 DDL；`bom_version=BOM-V1` | 修订 RFC 别名 |
| E-14 | §4.2 | 异常事件 RFC `target_ref`/`impact_start`/`impact_end`/`impact_qty`/`severity`；DDL `batch_or_order_no`/`outage_start_time`/`outage_end_time`/`affected_qty`，无 `severity` | 夹具按 DDL；严重度不落列，场景参数见 §9.2；`source_channel` 取 DDL 枚举 | 需要严重度分级时补列 |
| E-15 | §4.4 | RFC 列 `audit_decision_logs`，PG DDL 无该表；RFC 称 `plan_scenario_runs`/`plan_work_orders`，DDL 实名 `scm_plan_runs`/`scm_plan_scenarios`/`scm_work_order_packages` | 表名按 DDL；GS-06 决策与规则生效记录先由 expected JSON 承载 | P2 补审计表或复用 PG C 类保留表 |
| E-16 | §5.2 | 字典表 RFC 有 `data_source_view`、`display_name`、`plain_definition`、`version`；DDL 为 `display_name_zh`、`plain_explanation_zh`、`version_no`，无 `data_source_view` 列 | 字典夹具按 DDL 列；`data_source_view` 写入 `formula_inputs_json`；`formula_expression` 存可读算式 | P2 语义层读取时兼容 JSON 内来源字段 |
| E-17 | §4.3 | RFC `v_sem_kpi_comparison_base` 字段名 `inventory_dos_days`/`otif_rate` 为契约要求输出，DDL 视图没有；`profit_amount_nullable` DDL 已预留（一致） | KPI 计算列在 P0-3 真值表与 S4 expected 中冻结，DDL 视图不动 | P2 补语义视图列 |
| E-18 | §4.1 | RFC 要求 `dwd_scm_sales_order` 用 Duplicate Key，DDL 为 `UNIQUE KEY(tenant_id, order_no, order_line_no)` | 按 DDL 的 Unique Key 去重，订单状态更新以覆盖语义 | 后续统一数仓模型口径 |

## 13. 数据集假设与已知边界（待审核确认）

| 编号 | 假设 | 说明 |
| :--- | :--- | :--- |
| A-01 | 单工厂、单库存快照日（2027-01-03） | P0-3 只做 1 工厂；多工厂隔离在 P1 用第二条租户/工厂数据验证 |
| A-02 | 当日完工当日可用 | 不建模班次内完工时点；P0-3 以「日」为最小时间桶，避免甘特分钟级手算 |
| A-03 | MTS 日需求 = `max(日预测, 当日在手订单)` | 按 RFC §4.3「预测+在手大值」冻结；若「+」原意为相加，需在审核时纠正 |
| A-04 | MTO 有效安全库存 = 0 | `FG-MTS-02` 在 GS-02 切为 MTO 后，其主档 `safety_stock_qty=80` 不再作为安全库存下限 |
| A-05 | 生产换型首单计一次；换型时长按新 SKU 路线 | 简化建模；不含过敏原附加清洗（DDL 缺列） |
| A-06 | 加班上限按产线-日固定 2.00h（周一至周六），周日 0 | 来自控制面 `SHIFTS_CALENDAR` 的 `overtime_cap_hours`，DWS 同列同值 |
| A-07 | 利润列恒 NULL，不参与目标与对比排序 | RFC NG-01 与 ADR-04 |
| A-08 | 发货历史 30 天每天均有发运（含周末），MTO 无历史发运行 | 为了让日均预测为整常量，GS-07 的 OTIF 也能整除出 0.9000 / 0.8750 |
| A-09 | 原始物料在途只做齐套校验，不参与成品净需求 | 原料不进入 `v_sem_net_requirement_input` 成品排产毛需求，只进 BOM 齐套 |
| A-10 | 在途到货按 ETA 当日可用；不建模到货批次号与批次效期 | `dwd_scm_supply_in_transit` DDL 无批次/效期列；效期与临期判定只作用于 `dwd_scm_inventory_batch` 在库批次。原料在库批次 `mfg_date + shelf_life_days = expiry_date` |
| A-11 | 原料在库批次全部 `allocated_qty=0`，且按 FEFO（效期升序）齐套 | 与 §7.3 一致：`usable_available_qty` 只统计 `AVAILABLE` 且非临期批次 |

## 14. 本轮 S1 的验收钩子

- 规格中引用的所有 Doris/PG 表与列均可在两份 DDL 中定位；未定位项必须与 §12 勘误清单一一对应，未解释缺口 = 0。
- 全文不出现 RFC NG-05 规定的两个禁用晦涩词。
- GS-01 至 GS-07 全部在 §10 出现，每个 GS 至少 3 条机器可断言描述，且均标注 RFC 条款。
- 规格中的所有关键计算口径（预测、毛需求、净需求、安全库存、临期、质检、产能、换型、KPI、三方案目标）均有明确公式与舍入规则。

---

**变更记录**

| 版本 | 日期 | 变更内容 | 作者 |
| :--- | :--- | :--- | :--- |
| v1.0 | 2027-01-01 | 首版：冻结 P0-3 数据集范围、主数据、BOM/工艺、控制面与产能、需求/库存夹具、确定性公式、三方案目标、GS-01–GS-07 概要、DDL 勘误清单 | Lead |
| v1.0.1 | 2027-01-01 | S2 数据落地回补：① 修正 `B-RM01-2606` 的 `mfg_date` 为 2027-01-01；② 按 `mfg_date + shelf_life_days = expiry_date` 对齐 §7.1 成品批次的 `mfg_date`（效期与库存数量不变）；③ 补充 A-10（在途按 ETA 可用、不建模到货批次效期）与 A-11（原料批次 FEFO、allocated=0）；④ 夹具清单补 `fixtures/README.md` | Lead |
| v1.0.2 | 2027-01-01 | P0-3-Final 收口：① 工作簿迁移至纯英文 `data/v2_golden/SCM_v2_Golden_Dataset.xlsx` 并同步引用；② 保留 `EXP-GS06-R01` 并明确标注“人工显式升格 HARD 特例”，新增默认 `SOFT` 规则 `EXP-DEFAULT-SOFT-01`（权重 40、冲突预检 PASSED）；③ 固化 `fixtures/gs/`、`expected/GS-01..07.json`、`verify_golden_kit.py`；④ 修复 VRT 发现的 S09_KPI/S90_Checks 列宽截断并留档前后截图 | Lead |
