-- ==============================================================================
-- SCM v2 P0-2: PostgreSQL 控制面、业务数据字典、AI 经验规则与排程方案 DDL (PG 15+)
-- ==============================================================================
-- 设计约束（对应 RFC ADR-01 / ADR-03 / ADR-04 / ADR-05）：
--   1. 控制面配置、业务数据字典（含可配公式）、AI 经验规则全部版本化 + effective_from 生效。
--   2. 排程运行支持 MTS / MTO 快速切换，异常处理强制产出 A/B/C 三方案与四段式白话决策简报。
--   3. Phase 1 交付标准可执行工单包（不直写外部 ERP/MES/QMS）。
-- ==============================================================================

CREATE SCHEMA IF NOT EXISTS scm_v2;
SET search_path TO scm_v2, public;

-- 1. 控制面版本化配置表（产线、班次、5M1E 约束、MTS/MTO 默认模式）
CREATE TABLE IF NOT EXISTS cfg_control_plane_versions (
    id                      BIGSERIAL       PRIMARY KEY,
    tenant_id               VARCHAR(64)     NOT NULL,
    config_domain           VARCHAR(32)     NOT NULL CHECK (config_domain IN ('LINES', 'SHIFTS_CALENDAR', 'CONSTRAINTS_5M1E', 'PLANNING_MODE')),
    version_no              INT             NOT NULL,
    status                  VARCHAR(16)     NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT', 'ACTIVE', 'ARCHIVED')),
    effective_from          DATE            NOT NULL,
    payload_json            JSONB           NOT NULL,
    change_summary          TEXT            NULL,
    created_by              VARCHAR(64)     NOT NULL,
    approved_by             VARCHAR(64)     NULL,
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    activated_at            TIMESTAMPTZ     NULL,
    UNIQUE (tenant_id, config_domain, version_no)
);

CREATE INDEX IF NOT EXISTS idx_cfg_cp_active
    ON cfg_control_plane_versions (tenant_id, config_domain, status, effective_from DESC);

-- 2. 可执行业务数据字典（名词白话解释 + KPI 定义 + 版本化可配公式）
CREATE TABLE IF NOT EXISTS cfg_business_dictionary (
    id                      BIGSERIAL       PRIMARY KEY,
    tenant_id               VARCHAR(64)     NOT NULL,
    term_code               VARCHAR(64)     NOT NULL,
    display_name_zh         VARCHAR(128)    NOT NULL,
    term_category           VARCHAR(32)     NOT NULL CHECK (term_category IN ('TERM', 'KPI', 'FORMULA', 'RULE_PARAM')),
    plain_explanation_zh    TEXT            NOT NULL,   -- 鼠标悬停提示（白话，零晦涩缩写）
    formula_expression      TEXT            NULL,       -- 可执行受限表达式（仅 FORMULA/KPI 使用）
    formula_inputs_json     JSONB           NULL,       -- 依赖输入字段白名单
    version_no              INT             NOT NULL DEFAULT 1,
    effective_from          DATE            NOT NULL,
    preview_30d_impact_json JSONB           NULL,       -- 生效前 30 天历史数据影响预览摘要
    status                  VARCHAR(16)     NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('DRAFT', 'ACTIVE', 'ARCHIVED')),
    updated_by              VARCHAR(64)     NOT NULL,
    updated_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, term_code, version_no)
);

CREATE INDEX IF NOT EXISTS idx_cfg_dict_lookup
    ON cfg_business_dictionary (tenant_id, term_code, status, effective_from DESC);

-- 3. AI 经验规则库（自然语言 -> 结构化软/硬约束 -> 冲突预检 -> 确认生效）
CREATE TABLE IF NOT EXISTS ai_experience_rules (
    id                      BIGSERIAL       PRIMARY KEY,
    tenant_id               VARCHAR(64)     NOT NULL,
    rule_code               VARCHAR(64)     NOT NULL,
    title_zh                VARCHAR(256)    NOT NULL,
    raw_nl_text             TEXT            NOT NULL,   -- 业务人员原始口语/文档描述
    constraint_strength     VARCHAR(16)     NOT NULL DEFAULT 'SOFT' CHECK (constraint_strength IN ('SOFT', 'HARD')),
    priority_weight         INT             NOT NULL DEFAULT 50 CHECK (priority_weight BETWEEN 1 AND 100),
    scope_json              JSONB           NOT NULL,   -- 生效范围（工厂/产线/SKU/客户/时间窗）
    compiled_dsl_json       JSONB           NOT NULL,   -- 求解器可执行结构化约束 JSON
    conflict_check_status   VARCHAR(16)     NOT NULL DEFAULT 'PENDING' CHECK (conflict_check_status IN ('PENDING', 'PASSED', 'CONFLICT')),
    conflict_detail_json    JSONB           NULL,
    status                  VARCHAR(16)     NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT', 'ACTIVE', 'DISABLED', 'ARCHIVED')),
    source_exception_id     VARCHAR(64)     NULL,
    hit_count               INT             NOT NULL DEFAULT 0,
    created_by              VARCHAR(64)     NOT NULL,
    approved_by             VARCHAR(64)     NULL,
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, rule_code)
);

CREATE INDEX IF NOT EXISTS idx_ai_rules_active
    ON ai_experience_rules (tenant_id, status, constraint_strength, priority_weight DESC);

-- 4. 计划运行主表（记录 MTS / MTO 模式、触发源与控制面版本快照）
CREATE TABLE IF NOT EXISTS scm_plan_runs (
    run_id                  VARCHAR(64)     PRIMARY KEY,
    tenant_id               VARCHAR(64)     NOT NULL,
    planning_mode           VARCHAR(16)     NOT NULL CHECK (planning_mode IN ('MTS', 'MTO')),
    trigger_type            VARCHAR(32)     NOT NULL CHECK (trigger_type IN ('ROUTINE', 'RUSH_ORDER', 'LINE_OUTAGE', 'RM_QC_REJECT')),
    trigger_event_id        VARCHAR(64)     NULL,
    horizon_start_date      DATE            NOT NULL,
    horizon_end_date        DATE            NOT NULL,
    control_plane_snapshot  JSONB           NOT NULL,   -- 锁定本次运行的控制面/公式/规则版本号
    doris_snapshot_date     DATE            NOT NULL,
    run_status              VARCHAR(16)     NOT NULL DEFAULT 'RUNNING' CHECK (run_status IN ('RUNNING', 'READY', 'ADOPTED', 'FAILED')),
    selected_scenario_code  VARCHAR(8)      NULL CHECK (selected_scenario_code IN ('A', 'B', 'C')),
    created_by              VARCHAR(64)     NOT NULL,
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    adopted_at              TIMESTAMPTZ     NULL
);

CREATE INDEX IF NOT EXISTS idx_plan_runs_tenant
    ON scm_plan_runs (tenant_id, created_at DESC);

-- 5. 三方案对比表（A 保交期 / B 控成本换型 / C 平衡 + 四段式白话简报）
CREATE TABLE IF NOT EXISTS scm_plan_scenarios (
    id                      BIGSERIAL       PRIMARY KEY,
    run_id                  VARCHAR(64)     NOT NULL REFERENCES scm_plan_runs(run_id) ON DELETE CASCADE,
    tenant_id               VARCHAR(64)     NOT NULL,
    scenario_code           VARCHAR(8)      NOT NULL CHECK (scenario_code IN ('A', 'B', 'C')),
    scenario_label_zh       VARCHAR(64)     NOT NULL,   -- 保交期 / 控成本换型 / 平衡推荐
    is_recommended          BOOLEAN         NOT NULL DEFAULT FALSE,
    kpi_summary_json        JSONB           NOT NULL,   -- 准交率/换型次数/加班工时/齐套率/缺口数
    brief_what_changed      TEXT            NOT NULL,   -- 简报1：改动了什么
    brief_before_after      TEXT            NOT NULL,   -- 简报2：前后变化
    brief_impact            TEXT            NOT NULL,   -- 简报3：造成什么影响
    brief_why               TEXT            NOT NULL,   -- 简报4：为什么这么改动
    schedule_lines_json     JSONB           NOT NULL,   -- 求解器产出的确定性排程明细
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    UNIQUE (run_id, scenario_code)
);

-- 6. 标准可执行工单包（Phase 1 唯一输出物，不直写外部系统）
CREATE TABLE IF NOT EXISTS scm_work_order_packages (
    package_id              VARCHAR(64)     PRIMARY KEY,
    tenant_id               VARCHAR(64)     NOT NULL,
    run_id                  VARCHAR(64)     NOT NULL REFERENCES scm_plan_runs(run_id),
    scenario_code           VARCHAR(8)      NOT NULL CHECK (scenario_code IN ('A', 'B', 'C')),
    package_version         INT             NOT NULL DEFAULT 1,
    work_order_count        INT             NOT NULL,
    total_planned_qty       NUMERIC(18, 4)  NOT NULL,
    package_payload_json    JSONB           NOT NULL,   -- 含工单明细、齐套校验结果、换型提示、领料清单
    export_status           VARCHAR(16)     NOT NULL DEFAULT 'GENERATED' CHECK (export_status IN ('GENERATED', 'DOWNLOADED', 'CONFIRMED_EXEC')),
    created_by              VARCHAR(64)     NOT NULL,
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_wo_pkg_tenant
    ON scm_work_order_packages (tenant_id, created_at DESC);