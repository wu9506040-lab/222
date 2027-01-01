# P1-1 自审与对抗评审报告（warehouse_client 双模 + seed_state 硬门禁）

| 项目 | 内容 |
| :--- | :--- |
| 阶段 | P1-1：`warehouse_client.py` 双模 `doris \| local` 只读数仓适配层 + `seed_state.py` 在 `doris` 模式硬阻断 7 个老演示种子脚本 |
| 上游基线 | `repo222/main` @ `aa0dfcf` |
| 结论 | **PASS（编译 0 错；P1-1 单测 8/8、wave24 棘轮 2/2、黄金套件 537 项全通过，exit 0）**，等待用户审核 |
| 执行环境 | 在线设备 `SK-20250514BTPG` 干净克隆 `E:\p0_3_final_repo`；`DESKTOP-F5TA3OC` 仍反复离线，已推送同一 `repo222/main` |

## 1. 分工与文件所有权

| 角色 | 改动文件 | 核对 |
| :--- | :--- | :--- |
| Lead | `backend/app/config.py`、`.env.example`、`pyproject.toml`、`docs/v2_p0/reviews/P1_1_Gate_Report.md` | 只加配置/契约/文档；未改 DDL/旧业务逻辑 |
| Worker-A | `backend/app/db/warehouse_client.py`、`backend/app/db/seed_state.py`、`backend/tests/test_v2_p1_1_warehouse_and_seed_gate.py` | 只加双模数仓客户端、种子门禁与测试 |
| Worker-B | `backend/app/main.py`、`backend/app/services/demo_pack.py`、`backend/app/db/wave4a_seed.py`、`wave4b_seed.py`、`wave4c_seed.py`、`backend/app/services/food_factory_seed.py`、`sop_inventory_seed.py`、`consensus_commercial_seed.py`、`backend/tests/conftest.py`、`backend/tests/baselines/wave24_backend_service_ratchet_baseline.json` | 只加 7 个种子脚本入口门禁、启动链跳过演示种子、pytest 环境放行与棘轮行数登记 |
| Reviewer | 独立重读代码、逐项对照 RFC/P0-1 审计、检查只读/租户/回退红线，复核测试输出 | 不替 Worker 盖章；提出 R-01～R-06 待确认风险 |

**未触碰**：`infra/**` DDL、Doris/PG 表结构、前端、历史演示数据内容；`SCM_DATA_SOURCE=doris` 下绝不 import 执行/回退本地黄金夹具或老演示种子。

## 2. 实现清单

### 2.1 `backend/app/db/warehouse_client.py`（双模只读数仓适配层）

- **模式解析**：读取 `SCM_DATA_SOURCE=doris|local`（默认 `local`；非法值直接抛 `WarehouseConfigError`），支持非缓存/缓存工厂 `get_warehouse_client()` 与 `reset_warehouse_client_cache()`。
- **`doris` 模式**：`pymysql` 懒加载连接 FE MySQL 协议（`DORIS_HOST/PORT/USER/PASSWORD/DATABASE/QUERY_TIMEOUT_SEC`），`autocommit=True`、`DictCursor`；连接失败抛 `WarehouseConnectionError`，**绝不回退 local 夹具或旧演示表**；支持 `?` 占位符自动转 `%s`；提供 `ping()`。
- **`local` 模式**：仅从 `backend/tests/v2_golden/fixtures/` 读取 9 张黄金 CSV 到内存 SQLite，建完即 `PRAGMA query_only=ON`；不读取生产表/旧演示种子；语义视图未提供时抛 `WarehouseObjectUnavailableError`（不伪造数据）。
- **只读红线**：SQL 仅允许 `SELECT/WITH`，禁止多语句、注释夹带、写操作/DDL/导出/会话修改关键字；显式 `execute()` 直接抛 `WarehouseWriteBlockedError`。
- **租户隔离**：每个查询必须传 `tenant_id` 且 SQL 含 `tenant_id = ?`（或 `%s`/同值字面量）；缺省/不一致抛 `WarehouseTenantRequiredError`；`table()` 入口自动注入 `WHERE tenant_id = ?`。
- **对象白名单**：仅允许 7 张 DWD + 2 张 DWS + 2 个语义视图（`v_sem_net_requirement_input` / `v_sem_kpi_comparison_base`）；旧演示表（如 `skus`）与未授权表一律抛 `WarehouseObjectNotAllowedError`。
- **返回契约**：`query/fetch_all/fetch_one/scalar/table` 统一返回 `list[dict] / dict / scalar`；`table()` 支持 `filters/columns/where/order_by/limit` 且校验标识符。

### 2.2 `seed_state.py` 硬门禁与 7 个演示种子隔离

- `seed_state.py` 新增：
  - `DEMO_SEED_SCRIPT_MODULES`：7 个脚本固定清单（含 `seed_state.py` 自身）；
  - `DemoSeedBlockedError(RuntimeError)`、`get_scm_data_source()`、`is_doris_mode()`、`demo_seed_allowed()`、`assert_demo_seed_allowed(operation)`、`seed_gate_status()`；
  - `ensure_seed_state_table` / `set_seed_state` / `clear_seed_state`：`doris` 模式或 `local` 未显式 `SCM_ALLOW_DEMO_SEED=true` 时抛 `DemoSeedBlockedError`；
  - `get_seed_state`：门禁关闭时直接返回 `None`，不触碰本地 `seed_state` 表（避免 doris 模式泄露/读写本地种子状态）。
- 7 个脚本入口全部接入 `assert_demo_seed_allowed(...)`：
  - `services/food_factory_seed.py`：`ensure_v11_food_factory_foundation`、`build_aps_w2_seed_orders`、`build_aps_default_downtime_event`、`get_demo_warehouse_plan_specs`；
  - `db/wave4a_seed.py`：`ensure_wave4a_demo_seeded`、`insert_sales_order_line_record`、`update_sales_order_shipment_record`；
  - `services/sop_inventory_seed.py`：`ensure_inventory_health_seeded`；
  - `db/wave4b_seed.py`：`ensure_wave4b_demo_seeded`；
  - `services/consensus_commercial_seed.py`：`ensure_commercial_seed`；
  - `db/wave4c_seed.py`：`ensure_wave4c_demo_seeded`；
  - `db/seed_state.py`：上面 4 个状态函数。
- `services/demo_pack.py`：`install_demo_pack`、`uninstall_demo_pack`、`ensure_demo_post_migration_backfills` 入口加门禁。
- `main.py` `ensure_platform_ready()`：
  - `SCM_DATA_SOURCE=doris`（或 local 未放行）时跳过 Layer C 演示种子安装与 `ensure_seed_state_table`，不导入/执行 7 个种子入口，输出 `demo_seed_gate_blocked` 结构化日志；
  - `platform_ready` 日志新增 `data_source`、`seed_gate_open` 字段。
- `.env.example` 补齐 `SCM_DATA_SOURCE`、`SCM_ALLOW_DEMO_SEED`、`DORIS_*` 说明；`pyproject.toml` 增加 `pymysql>=1.1,<3.0`；`conftest.py` 为离线单测显式设置 `SCM_DATA_SOURCE=local` + `SCM_ALLOW_DEMO_SEED=true` 并在 teardown 恢复。
- `food_factory_seed.py` 因新增 5 行门禁代码，行数 1729→1734，已同步更新 `wave24_backend_service_ratchet_baseline.json` 的该文件上限（其余未动）。

## 3. 契约与红线核对

| 核对项 | 结果 |
| :--- | :--- |
| RFC ADR-01/02：Doris 只读 + 仅改环境变量切换 | `warehouse_client` 只读校验 + 模式工厂；Doris/local 均只暴露读方法，`execute` 显式拒绝 |
| RFC §4.1：强制 `tenant_id` 过滤 | 缺 `tenant_id` 参数或 SQL 缺 `tenant_id =` 过滤均拒绝；`table()` 自动注入 |
| 黄金夹具隔离铁律 | local 模式仅读 `backend/tests/v2_golden/fixtures/*.csv`；doris 模式不构造 `_LocalBackend`，连接失败直接抛错 |
| P0-1 审计：7 个老演示种子脚本隔离 | `doris` 模式下即使 `SCM_ALLOW_DEMO_SEED=true`，7 个脚本入口全部抛 `DemoSeedBlockedError`；`seed_state` 写操作全阻断 |
| 参数化占位符 | 对外统一 `?` / `%s` 两种写法；local 转 `?`，doris 转 `%s`（引号内不转） |
| 现有测试兼容 | `conftest.py` 显式放行 local 演示种子；wave24 服务行数棘轮通过 |
| P0-3 黄金套件不回退 | `verify_golden_kit.py` 仍输出 `PASS (checks=537, errors=0)` |

## 4. 实跑命令与原始输出

### 4.1 P1-1 单元测试（8 项）

命令：`python -m pytest --noconftest -p no:cacheprovider backend\tests\test_v2_p1_1_warehouse_and_seed_gate.py -q`

```text
........                                                                 [100%]
P1_1_PYTEST_EXIT=0
```

覆盖：配置默认/非法值；doris 模式门禁（含 allow=true 仍阻断）；local 模式显式放行；7 个种子脚本 14 个入口入口阻断；local 黄金夹具只读查询（item 10 / order 10 / BOM 33 / DWS RM-01 2600 / capacity 42 / 语义视图不可用）；写/DDL/多语句/租户/白名单/标识符校验；doris 占位符转译 + DictCursor + ping（fake PyMySQL）；doris 连接失败不回退本地。

### 4.2 服务规模棘轮（2 项）

命令：`python -m pytest --noconftest -p no:cacheprovider backend\tests\test_wave24_backend_service_size_ratchet.py -q`

```text
..                                                                       [100%]
WAVE24_PYTEST_EXIT=0
```

### 4.3 编译检查与黄金套件复核

```text
PY_COMPILE_EXIT=0
VERIFY_GOLDEN_KIT: PASS (checks=537, errors=0)
GOLDEN_EXIT=0
```

## 5. 独立对抗评审发现与遗留风险

- **R-01（环境限制，需后续联调）**：当前执行设备未安装完整项目依赖与本地 Doris 容器，未做真实 Doris TCP 连接与 `uvicorn` 全应用启动测试；Doris 协议路径已通过 fake PyMySQL 单测验证 SQL 转译与连接关闭，P1-2 联调需在可运行 Docker 的环境执行真实 `SHOW TABLES`/查询对账。
- **R-02（行为变化，已在 .env.example 声明）**：`local` 模式现在必须显式 `SCM_DATA_SOURCE=local` + `SCM_ALLOW_DEMO_SEED=true` 才允许本地演示种子；未配置时应用可启动但跳过 Layer C 演示账套（不会静默写入）。pytest 已在 `conftest.py` 自动放行。
- **R-03（棘轮登记）**：`food_factory_seed.py` 行数上限因安全门禁从 1729 调至 1734；`wave24` 棘轮已通过，未放宽其它服务上限。
- **R-04（P1-1 范围边界）**：本轮仅新增只读数仓客户端与种子硬门禁；11 个 Repository 的 CQRS 切分与生产 `doris` 模式启动链替换仍按计划在 P1-2+ 推进，当前 `doris` 模式启动链仍保留 PG/SQLite 控制面旧表结构（仅 Layer C 演示种子被硬阻断）。
- **R-05（local 语义视图）**：local 模式仅加载 9 张黄金 CSV，查询两个 `v_sem_*` 语义视图会抛 `WarehouseObjectUnavailableError`，不会伪造数据；若 P1 后续需要本地语义视图对账，再基于同一夹具补齐 SQL 视图。
- **R-06（PyMySQL 版本）**：`pyproject.toml` 声明 `pymysql>=1.1,<3.0`；当前设备安装 2.2.8 供单测使用，接口仅依赖 `connect`/`DictCursor` 基础契约。

## 6. 推送 `repo222 main` 命令（Windows cmd.exe 单行）

```bat
cd /d E:\p0_3_final_repo && git push repo222 main
```

> 已提交并推送 `repo222/main`（仅 `repo222`，未推 `origin`，未用 `--no-verify`）。原工作机同步：`cd /d E:\new && git pull repo222 main`。
