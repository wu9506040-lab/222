-- ==============================================================================
-- SCM v2 P0-2: Apache Doris 标准数仓 DDL 与语义视图契约 (Doris 2.1+)
-- ==============================================================================
-- 设计约束（对应 RFC ADR-01 / ADR-02）：
--   1. 全表首列强制为 tenant_id，实现多租户天然隔离。
--   2. 本地单节点 BE 使用 "replication_num" = "1"；迁移至公司生产集群时统一改为 "3"。
--   3. 上层 SCM 只通过语义视图 (v_sem_*) 或只读 DWD/DWS 取数，禁止向 Doris 写业务状态。
--   4. 利润不纳入 Phase 1 排程目标，但 v_sem_kpi_comparison_base 预留 profit_amount_nullable 联表槽位。
-- ==============================================================================

CREATE DATABASE IF NOT EXISTS scm_dw;
USE scm_dw;

-- ==============================================================================
-- 一、DWD 明细事实与主数据层（7 张标准契约表）
-- ==============================================================================

-- 1. SKU / 物料主数据表
CREATE TABLE IF NOT EXISTS dwd_scm_item_master (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID（强制首列）',
    item_code               VARCHAR(64)     NOT NULL COMMENT '物料/SKU编码',
    item_name               VARCHAR(256)    NOT NULL COMMENT '物料/SKU名称',
    item_type               VARCHAR(16)     NOT NULL COMMENT 'FG=成品 / SFG=半成品 / RM=原料 / PKG=包材',
    category_code           VARCHAR(64)     NULL     COMMENT '品类编码',
    base_uom                VARCHAR(16)     NOT NULL COMMENT '基本计量单位（箱/吨/件）',
    shelf_life_days         INT             NULL     COMMENT '保质期（天），非效期品为NULL',
    min_order_qty           DECIMAL(18, 4)  DEFAULT '0' COMMENT '最小批量/MOQ',
    safety_stock_qty        DECIMAL(18, 4)  DEFAULT '0' COMMENT '默认安全库存（控制面可覆写）',
    default_factory_code    VARCHAR(64)     NULL     COMMENT '默认生产工厂编码',
    abc_class               VARCHAR(8)      NULL     COMMENT 'ABC分类（A/B/C）',
    status                  VARCHAR(16)     DEFAULT 'ACTIVE' COMMENT 'ACTIVE / INACTIVE',
    updated_at              DATETIME        NOT NULL COMMENT '源系统更新时间'
)
UNIQUE KEY(tenant_id, item_code)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
    "replication_num" = "1",
    "enable_unique_key_merge_on_write" = "true"
);

-- 2. BOM 与工艺路线基准表
CREATE TABLE IF NOT EXISTS dwd_scm_bom_routing (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    factory_code            VARCHAR(64)     NOT NULL COMMENT '工厂编码',
    parent_item_code        VARCHAR(64)     NOT NULL COMMENT '父项SKU编码',
    child_item_code         VARCHAR(64)     NOT NULL COMMENT '子项原料/半成品编码',
    bom_version             VARCHAR(32)     NOT NULL COMMENT 'BOM版本号',
    line_code               VARCHAR(64)     NOT NULL COMMENT '适配产线编码',
    qty_per_parent          DECIMAL(18, 6)  NOT NULL COMMENT '单位用量',
    scrap_rate              DECIMAL(8, 4)   DEFAULT '0.0000' COMMENT '标准损耗率',
    std_rate_per_hour       DECIMAL(18, 4)  NOT NULL COMMENT '标准产线节拍（基本单位/小时）',
    std_changeover_minutes  INT             DEFAULT '30' COMMENT '标准换型清洗时长（分钟）',
    is_primary              TINYINT         DEFAULT '1' COMMENT '1=主路线/主料，0=替代路线/替代料',
    effective_from          DATE            NOT NULL COMMENT '生效日期',
    effective_to            DATE            NULL     COMMENT '失效日期',
    updated_at              DATETIME        NOT NULL COMMENT '更新时间'
)
UNIQUE KEY(tenant_id, factory_code, parent_item_code, child_item_code, bom_version, line_code)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
    "replication_num" = "1",
    "enable_unique_key_merge_on_write" = "true"
);

-- 3. 客户销售订单与插单表
CREATE TABLE IF NOT EXISTS dwd_scm_sales_order (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    order_no                VARCHAR(64)     NOT NULL COMMENT '销售订单号',
    order_line_no           INT             NOT NULL COMMENT '订单行号',
    customer_code           VARCHAR(64)     NOT NULL COMMENT '客户编码',
    customer_tier           VARCHAR(16)     DEFAULT 'B' COMMENT '客户等级（KA/A/B/C）',
    factory_code            VARCHAR(64)     NULL     COMMENT '履约工厂编码',
    warehouse_code          VARCHAR(64)     NULL     COMMENT '发货仓库编码',
    item_code               VARCHAR(64)     NOT NULL COMMENT '成品SKU编码',
    order_qty               DECIMAL(18, 4)  NOT NULL COMMENT '订单需求数量',
    shipped_qty             DECIMAL(18, 4)  DEFAULT '0' COMMENT '已发运数量',
    open_qty                DECIMAL(18, 4)  NOT NULL COMMENT '未交付余量（order_qty - shipped_qty）',
    due_date                DATE            NOT NULL COMMENT '要求交期',
    min_remain_shelf_ratio  DECIMAL(6, 4)   DEFAULT '0.6667' COMMENT '客户要求最低剩余保质期比例（如2/3）',
    is_rush_order           TINYINT         DEFAULT '0' COMMENT '1=紧急插单，0=常规订单',
    priority_level          INT             DEFAULT '5' COMMENT '优先级（1最高，9最低）',
    order_status            VARCHAR(16)     NOT NULL COMMENT 'OPEN / PARTIAL / CLOSED / CANCELLED',
    created_at              DATETIME        NOT NULL COMMENT '下单时间',
    updated_at              DATETIME        NOT NULL COMMENT '更新时间'
)
UNIQUE KEY(tenant_id, order_no, order_line_no)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
    "replication_num" = "1",
    "enable_unique_key_merge_on_write" = "true"
);

-- 4. 历史日发运事实表（MTS 需求预测基线输入）
CREATE TABLE IF NOT EXISTS dwd_scm_shipment_daily (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    ship_date               DATE            NOT NULL COMMENT '发运日期',
    factory_code            VARCHAR(64)     NOT NULL COMMENT '发货工厂编码',
    warehouse_code          VARCHAR(64)     NOT NULL COMMENT '发货仓库编码',
    channel_code            VARCHAR(64)     NOT NULL COMMENT '销售渠道编码',
    item_code               VARCHAR(64)     NOT NULL COMMENT '成品SKU编码',
    shipped_qty             DECIMAL(18, 4)  NOT NULL COMMENT '实际发运数量',
    on_time_qty             DECIMAL(18, 4)  NOT NULL COMMENT '准时发运数量',
    is_promo_flag           TINYINT         DEFAULT '0' COMMENT '1=促销期发运，0=常态发运',
    etl_loaded_at           DATETIME        NOT NULL COMMENT '数仓入库时间'
)
DUPLICATE KEY(tenant_id, ship_date, factory_code, warehouse_code, channel_code, item_code)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
    "replication_num" = "1"
);

-- 5. 统一批次库存事实表（成品 / 半成品 / 原料合一）
CREATE TABLE IF NOT EXISTS dwd_scm_inventory_batch (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    snapshot_date           DATE            NOT NULL COMMENT '库存快照日期',
    warehouse_code          VARCHAR(64)     NOT NULL COMMENT '仓库编码',
    item_code               VARCHAR(64)     NOT NULL COMMENT '物料/SKU编码',
    batch_no                VARCHAR(64)     NOT NULL COMMENT '批次号',
    item_type               VARCHAR(16)     NOT NULL COMMENT 'FG / SFG / RM / PKG',
    on_hand_qty             DECIMAL(18, 4)  NOT NULL COMMENT '账面现存量',
    allocated_qty           DECIMAL(18, 4)  DEFAULT '0' COMMENT '已硬锁定数量',
    qc_status               VARCHAR(16)     NOT NULL COMMENT 'AVAILABLE / QUARANTINE / REJECTED / EXPIRED',
    mfg_date                DATE            NULL     COMMENT '生产日期',
    expiry_date             DATE            NULL     COMMENT '失效日期',
    updated_at              DATETIME        NOT NULL COMMENT 'WMS/QMS更新时间'
)
UNIQUE KEY(tenant_id, snapshot_date, warehouse_code, item_code, batch_no)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
    "replication_num" = "1",
    "enable_unique_key_merge_on_write" = "true"
);

-- 6. 供给在途事实表（采购在途 / 调拨在途 / 委外在途）
CREATE TABLE IF NOT EXISTS dwd_scm_supply_in_transit (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    supply_doc_no           VARCHAR(64)     NOT NULL COMMENT '供给单号（PO/调拨单/委外单）',
    supply_line_no          INT             NOT NULL COMMENT '单据行号',
    supply_type             VARCHAR(16)     NOT NULL COMMENT 'PO / TRANSFER / SUBCONTRACT',
    target_warehouse_code   VARCHAR(64)     NOT NULL COMMENT '目标收货仓库',
    item_code               VARCHAR(64)     NOT NULL COMMENT '物料/SKU编码',
    in_transit_qty          DECIMAL(18, 4)  NOT NULL COMMENT '在途未入库数量',
    eta_date                DATE            NOT NULL COMMENT '预计到货日期（ETA）',
    supplier_code           VARCHAR(64)     NULL     COMMENT '供应商编码',
    supply_status           VARCHAR(16)     NOT NULL COMMENT 'IN_TRANSIT / DELAYED / ARRIVED / CANCELLED',
    updated_at              DATETIME        NOT NULL COMMENT '更新时间'
)
UNIQUE KEY(tenant_id, supply_doc_no, supply_line_no)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
    "replication_num" = "1",
    "enable_unique_key_merge_on_write" = "true"
);

-- 7. 异常事件流事实表（3 类核心重排触发源）
CREATE TABLE IF NOT EXISTS dwd_scm_exception_event (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    event_id                VARCHAR(64)     NOT NULL COMMENT '异常事件唯一ID',
    event_type              VARCHAR(32)     NOT NULL COMMENT 'RUSH_ORDER / LINE_OUTAGE / RM_QC_REJECT',
    event_time              DATETIME        NOT NULL COMMENT '异常发生时间',
    factory_code            VARCHAR(64)     NULL     COMMENT '影响工厂编码',
    line_code               VARCHAR(64)     NULL     COMMENT '影响产线编码（停机类）',
    item_code               VARCHAR(64)     NULL     COMMENT '影响SKU或原料编码',
    batch_or_order_no       VARCHAR(64)     NULL     COMMENT '关联订单号或来料批次号',
    affected_qty            DECIMAL(18, 4)  NULL     COMMENT '影响数量（插单量或来料不合格扣减量）',
    outage_start_time       DATETIME        NULL     COMMENT '停机/缺人开始时间',
    outage_end_time         DATETIME        NULL     COMMENT '预计恢复时间',
    source_channel          VARCHAR(32)     NOT NULL COMMENT 'MES / QMS / ERP / MANUAL_VOICE / MANUAL_FILE',
    raw_description         VARCHAR(1024)   NULL     COMMENT '原始异常描述文本',
    etl_loaded_at           DATETIME        NOT NULL COMMENT '入库时间'
)
DUPLICATE KEY(tenant_id, event_id, event_type, event_time)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
    "replication_num" = "1"
);

-- ==============================================================================
-- 二、DWS 预聚合宽表层（2 张核心汇总表）
-- ==============================================================================

-- 1. 可用库存宽表（按快照日 × 仓库 × 物料汇总：总库存、可排可用量、质检冻结量、临期风险量）
CREATE TABLE IF NOT EXISTS dws_scm_inventory_available (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    snapshot_date           DATE            NOT NULL COMMENT '快照日期',
    warehouse_code          VARCHAR(64)     NOT NULL COMMENT '仓库编码',
    item_code               VARCHAR(64)     NOT NULL COMMENT '物料/SKU编码',
    item_type               VARCHAR(16)     NOT NULL COMMENT 'FG / SFG / RM / PKG',
    total_on_hand_qty       DECIMAL(18, 4)  NOT NULL COMMENT '账面总库存',
    usable_available_qty    DECIMAL(18, 4)  NOT NULL COMMENT '净可用库存（合格且未锁定且未过临期线）',
    qc_blocked_qty          DECIMAL(18, 4)  DEFAULT '0' COMMENT '质检待判/不合格冻结量',
    near_expiry_qty         DECIMAL(18, 4)  DEFAULT '0' COMMENT '临期风险库存量',
    in_transit_7d_qty       DECIMAL(18, 4)  DEFAULT '0' COMMENT '未来7天预计到货在途量',
    refreshed_at            DATETIME        NOT NULL COMMENT '汇总刷新时间'
)
UNIQUE KEY(tenant_id, snapshot_date, warehouse_code, item_code)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
    "replication_num" = "1",
    "enable_unique_key_merge_on_write" = "true"
);

-- 2. 产线日可用产能宽表（由控制面班次日历同步 + 异常停机扣减）
CREATE TABLE IF NOT EXISTS dws_scm_line_capacity_daily (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    calendar_date           DATE            NOT NULL COMMENT '日历日期',
    factory_code            VARCHAR(64)     NOT NULL COMMENT '工厂编码',
    line_code               VARCHAR(64)     NOT NULL COMMENT '产线编码',
    planned_shift_hours     DECIMAL(8, 2)   NOT NULL COMMENT '控制面排班总工时（小时）',
    overtime_cap_hours      DECIMAL(8, 2)   DEFAULT '0.00' COMMENT '允许最大加班工时（小时）',
    downtime_deduct_hours   DECIMAL(8, 2)   DEFAULT '0.00' COMMENT '异常停机/保养扣减工时（小时）',
    net_available_hours     DECIMAL(8, 2)   NOT NULL COMMENT '净可用排产工时（小时）',
    control_plane_version   VARCHAR(32)     NOT NULL COMMENT '来源控制面配置版本号',
    refreshed_at            DATETIME        NOT NULL COMMENT '刷新时间'
)
UNIQUE KEY(tenant_id, calendar_date, factory_code, line_code)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
    "replication_num" = "1",
    "enable_unique_key_merge_on_write" = "true"
);

-- ==============================================================================
-- 三、Semantic 语义视图层（2 个稳定语义契约视图，隔离未来公司数仓表结构差异）
-- ==============================================================================

-- 1. 净需求输入语义视图（统一支撑 MTS 与 MTO 快切计算）
--    说明：MTO 模式下上层服务直接取 open_order_qty（预测权重=0）；
--          MTS 模式下上层服务将 PG 预测基线与本视图的 open_order_qty / usable_available_qty / in_transit_qty 对齐求解。
CREATE OR REPLACE VIEW v_sem_net_requirement_input AS
WITH latest_inv AS (
    SELECT
        inv.tenant_id,
        inv.item_code,
        SUM(inv.usable_available_qty) AS usable_available_qty,
        SUM(inv.qc_blocked_qty)       AS qc_blocked_qty,
        SUM(inv.near_expiry_qty)      AS near_expiry_qty
    FROM dws_scm_inventory_available inv
    INNER JOIN (
        SELECT tenant_id, MAX(snapshot_date) AS max_dt
        FROM dws_scm_inventory_available
        GROUP BY tenant_id
    ) latest
        ON inv.tenant_id = latest.tenant_id
       AND inv.snapshot_date = latest.max_dt
    GROUP BY inv.tenant_id, inv.item_code
),
open_orders AS (
    SELECT
        tenant_id,
        item_code,
        due_date,
        SUM(open_qty)                                         AS open_order_qty,
        SUM(CASE WHEN is_rush_order = 1 THEN open_qty ELSE 0 END) AS rush_order_qty,
        MIN(priority_level)                                   AS highest_priority
    FROM dwd_scm_sales_order
    WHERE order_status IN ('OPEN', 'PARTIAL')
      AND open_qty > 0
    GROUP BY tenant_id, item_code, due_date
),
in_transit AS (
    SELECT
        tenant_id,
        item_code,
        eta_date,
        SUM(in_transit_qty) AS in_transit_qty
    FROM dwd_scm_supply_in_transit
    WHERE supply_status IN ('IN_TRANSIT', 'DELAYED')
      AND in_transit_qty > 0
    GROUP BY tenant_id, item_code, eta_date
)
SELECT
    m.tenant_id,
    m.item_code,
    m.item_name,
    m.item_type,
    m.base_uom,
    m.default_factory_code,
    m.min_order_qty,
    m.safety_stock_qty,
    o.due_date,
    COALESCE(o.open_order_qty, 0)           AS open_order_qty,
    COALESCE(o.rush_order_qty, 0)           AS rush_order_qty,
    COALESCE(o.highest_priority, 5)         AS highest_priority,
    COALESCE(i.usable_available_qty, 0)     AS usable_available_qty,
    COALESCE(i.qc_blocked_qty, 0)           AS qc_blocked_qty,
    COALESCE(i.near_expiry_qty, 0)          AS near_expiry_qty,
    COALESCE(SUM(t.in_transit_qty), 0)      AS eta_in_transit_qty
FROM dwd_scm_item_master m
LEFT JOIN open_orders o
    ON m.tenant_id = o.tenant_id AND m.item_code = o.item_code
LEFT JOIN latest_inv i
    ON m.tenant_id = i.tenant_id AND m.item_code = i.item_code
LEFT JOIN in_transit t
    ON m.tenant_id = t.tenant_id AND m.item_code = t.item_code AND t.eta_date <= o.due_date
WHERE m.status = 'ACTIVE'
GROUP BY
    m.tenant_id,
    m.item_code,
    m.item_name,
    m.item_type,
    m.base_uom,
    m.default_factory_code,
    m.min_order_qty,
    m.safety_stock_qty,
    o.due_date,
    o.open_order_qty,
    o.rush_order_qty,
    o.highest_priority,
    i.usable_available_qty,
    i.qc_blocked_qty,
    i.near_expiry_qty;

-- 2. KPI 方案对比基线语义视图（预留未来财务利润联邦槽位）
CREATE OR REPLACE VIEW v_sem_kpi_comparison_base AS
SELECT
    o.tenant_id,
    o.due_date                                              AS kpi_date,
    o.factory_code,
    o.item_code,
    m.item_name,
    SUM(o.order_qty)                                        AS total_order_qty,
    SUM(o.shipped_qty)                                      AS total_shipped_qty,
    SUM(o.open_qty)                                         AS total_open_qty,
    SUM(CASE WHEN o.is_rush_order = 1 THEN o.open_qty ELSE 0 END) AS total_rush_open_qty,
    -- Phase 1 明确不做利润计算；预留可空联邦槽位，未来直接联接公司财务宽表即可点亮驾驶舱
    CAST(NULL AS DECIMAL(18, 2))                            AS profit_amount_nullable
FROM dwd_scm_sales_order o
LEFT JOIN dwd_scm_item_master m
    ON o.tenant_id = m.tenant_id AND o.item_code = m.item_code
WHERE o.order_status <> 'CANCELLED'
GROUP BY
    o.tenant_id,
    o.due_date,
    o.factory_code,
    o.item_code,
    m.item_name;
