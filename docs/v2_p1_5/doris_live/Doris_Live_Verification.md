# SCM v2 真实 Apache Doris 联调与截图验证记录

- 时间：2027-01-02（Asia/Shanghai）
- 宿主机：`DESKTOP-F5TA3OC`（Docker Desktop 4.78.0 / Engine 29.5.3，WSL2 `docker-desktop`）
- 代码基线：`repo222/main` `b9c111b` + 本轮真库实跑根因修复 1 处（`backend/app/db/repositories/mfg_engineering_repo.py`）
- 结论：**真实 Doris 2.1.7 单节点（1 FE + 1 BE）已拉起；9 张表 247 行真实灌入；2 个语义视图校验通过；`SCM_DATA_SOURCE=doris` 下 `GS-01..GS-07` 57/57 对账通过；真实 `doris` 后端驱动 Playwright 全链路验收 93 项断言、16 张截图、0 console/page/HTTP 异常。**

## 1. 真实集群状态

`docs/v2_p1_5/doris_live/docker_ps.txt`：

```text
scm-doris-fe    apache/doris:2.1.7-fe    Up ...    0.0.0.0:8030->8030/tcp, 0.0.0.0:9030->9030/tcp
scm-doris-be    apache/doris:2.1.7-be    Up ...    0.0.0.0:8040->8040/tcp
```

`docs/v2_p1_5/doris_live/doris_backends.json`：

```json
{
  "HeartbeatPort": "9050",
  "BePort": "9060",
  "HttpPort": "8040",
  "Alive": "true",
  "SystemDecommissioned": "false",
  "TabletNum": "58",
  "TotalCapacity": "1006.854 GB",
  "Version": "doris-2.1.7-rc03-443e87e203",
  "ErrMsg": ""
}
```

`docs/v2_p1_5/doris_live/docker_stats.txt`（实跑时点）：

```text
scm-doris-fe    805MiB / 7.757GiB    21.02%
scm-doris-be    1.785GiB / 7.757GiB  6.48%
```

## 2. 真实启动过程中暴露的环境/契约问题与处理（未伪造）

1. **镜像 Tag 不存在**：仓库基线 `infra/doris/docker-compose.doris.yml` 使用 `apache/doris:2.1.7-fe` / `apache/doris:2.1.7-be`，Docker Hub 官方实际 Tag 为 `apache/doris:fe-ubuntu-2.1.7` / `apache/doris:be-ubuntu-2.1.7`。本轮通过华为 SWR 同步镜像拉取成功后本地 `docker tag` 为基线名称，未改冻结 compose 文件。
2. **FE_SERVERS / BE_ADDR 必须为 IP**：2.1.7 镜像 entrypoint 正则拒绝 `fe1:doris-fe:9010`、`doris-be:9050` 主机名写法，分别要求 `fe1:172.28.0.10:9010` 与 `172.28.0.11:9050`；本轮用同网段静态 IP（`doris_net` 172.28.0.0/24）手动 `docker run` 启动，数据卷/端口与 compose 一致。
3. **BE 启动两个内核前置**：Docker VM 重启后会重置 `vm.max_map_count`，需 `wsl -d docker-desktop -u root sysctl -w vm.max_map_count=2000000`；且 Doris `start_be.sh` 检测到 VM 默认 2G swap 会直接退出，本轮执行 `wsl -d docker-desktop -u root swapoff -a` 后 BE 正常启动并保持 Alive。
4. **实跑抓出的真实代码 Bug**：`mfg_engineering_repo.list_bom_routing_warehouse` 原 SQL 含 `OR effective_to = ''`，真实 Doris 对 `DATETIME` 列执行 `CAST('' AS datetimev2(0))` 报 `1105 Incorrect datetime value`（本地 SQLite 夹具因空串容错未暴露）。已根因修复为 `effective_to IS NULL OR effective_to >= ?`（与 Doris 空值语义、本地 CSV `"" -> None` 语义一致），修复后真库对账通过。

## 3. 真实灌数与 GS-01..GS-07 端到端（原始日志见 `load_golden_to_doris_live.log`）

实际命令：

```bat
cd /d E:\new
E:\new\.venv\Scripts\python.exe infra\doris\load_golden_to_doris.py
```

真实输出：

```text
[OK] DDL executed: statements=13 tables=9 views=2
[OK] table dwd_scm_item_master: rows=10 (file=dwd_scm_item_master.csv)
[OK] table dwd_scm_bom_routing: rows=33 (file=dwd_scm_bom_routing.csv)
[OK] table dwd_scm_sales_order: rows=10 (file=dwd_scm_sales_order.csv)
[OK] table dwd_scm_shipment_daily: rows=120 (file=dwd_scm_shipment_daily.csv)
[OK] table dwd_scm_inventory_batch: rows=16 (file=dwd_scm_inventory_batch.csv)
[OK] table dwd_scm_supply_in_transit: rows=7 (file=dwd_scm_supply_in_transit.csv)
[OK] table dwd_scm_exception_event: rows=0 (file=dwd_scm_exception_event.csv)
[OK] table dws_scm_inventory_available: rows=9 (file=dws_scm_inventory_available.csv)
[OK] table dws_scm_line_capacity_daily: rows=42 (file=dws_scm_line_capacity_daily.csv)
[OK] view v_sem_net_requirement_input: tenant=T_GD01 rows=14
[OK] view v_sem_kpi_comparison_base: tenant=T_GD01 rows=10
[OK] v_sem_kpi_comparison_base.profit_amount_nullable all NULL
[OK] SCM_DATA_SOURCE=doris GS-01..07 reconciliation PASS
GS_RECONCILIATION: PASS scenarios=7 checks=57 passed=57 failed=0
DORIS_LOADER: PASS tables=9 rows=247 views=2 e2e=PASS
```

退出码：`0`。

## 4. 真实 `SCM_DATA_SOURCE=doris` 后端 + 实机 UI 截图

启动环境变量：

```text
PLATFORM_DB_PATH=E:\new\var\p15_doris.db
SCM_DATA_SOURCE=doris
DORIS_HOST=127.0.0.1
DORIS_PORT=9030
DORIS_USER=root
DORIS_PASSWORD=
DORIS_DATABASE=scm_dw
```

- 后端就绪日志：`platform_ready ... data_source: "doris"`（见 `server_doris.log`）。
- 真实接口抽查：
  - `GET /api/v1/v2/planning/scopes` → `[("T_GD01","FAC01")]`
  - `GET /api/v1/v2/planning/context` → 6 个 SKU、基线 KPI `otif_rate=1.0 / dos=2.3 / changeover=12 次/530 分 / ending=450 / profit_amount_nullable=None`
  - `GET /api/v1/v2/planning/stages` → 四阶段完整；需求来源汇总 `forecast_total=1400 / sales_order_open_total=1475 / effective_gross_total=2740 / MTS 4 个 / MTO 2 个`
- Playwright 实机全链路（`frontend/scripts/v2_p1_5_full_chain_audit.mjs`）对 `http://127.0.0.1:8021` 实跑：

```text
P1_5_AUDIT_RESULT={"passed":true,"assertions":93,"screenshots":16,"console_errors":0,"page_errors":0,"unexpected_http_errors":0,"downloads":2,"v2_requests":75}
AUDIT_EXIT=0
```

- 截图目录：`docs/v2_p1_5/doris_live/screenshots/`（16 张，1440×900 与 1280×800），结果汇总 `p1_5_audit_result.json`。
- 已人工核验关键截图：
  - `01_workbench_1440x900.png`：真实 Doris 数据渲染主工作台，基线 28 张工单、OTIF 100%、DOS 2.30 天、换型 12 次/530 分、期末 450 箱；
  - `05_rush_result_1440x900.png`：紧急插单三方案（A 100% / B 87.46% / C 100%）及财务行；
  - `07_derating_result_1440x900.png`：降载 50% 三方案，硬约束均“通过”；
  - `10_config_center_1280x800.png`：配置中心 1280 视口正常无溢出；
  - 全流程无“白盒/沙盘/利润计算”违禁词，无控制台/页面/非预期 HTTP 错误。

## 5. 可复跑命令

```bat
cd /d E:\new && E:\new\.venv\Scripts\python.exe infra\doris\load_golden_to_doris.py
```

```bat
cd /d E:\new && set SCM_DATA_SOURCE=doris && set DORIS_HOST=127.0.0.1 && set DORIS_PORT=9030 && set DORIS_USER=root && set DORIS_DATABASE=scm_dw && E:\new\.venv\Scripts\python.exe backend\tests\v2_golden\gs_reconciler.py
```

## 6. 说明与残余环境注意

- 控制面（产线/班次/5M1E/字典/规则/基线工单）仍按设计在 SQLite/PG 控制面，Doris 仅作为只读事实与主数据层；`doris` 模式真实读取 Doris 9 张表/视图。
- 基线 `docker-compose.doris.yml` 的 Tag 与主机名 env 与官方 2.1.7 镜像不兼容，建议后续单独修订基线 compose（本轮因属 P0-2 冻结基线未改动，只在本记录中给出实测可行配置）。
- Docker Desktop 重启会重置 `vm.max_map_count` 与 swap，重启后需重新执行第 2 节两条 WSL 准备命令再启动 BE。
