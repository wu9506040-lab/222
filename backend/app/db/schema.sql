-- 产销一体智能平台 · 统一数据中台 Schema (SQLite WAL)
-- 覆盖六大域：主数据 / 需求预测与事件 / 供应与工单 / S&OP与APS / 知识库与SKU画像 / 运维与AI编排审计

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- ============================================================================
-- 1. 主数据域
-- ============================================================================

CREATE TABLE IF NOT EXISTS enterprise_config (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    enterprise_name TEXT NOT NULL DEFAULT '',
    industry_tpl    TEXT NOT NULL DEFAULT '',
    planning_mode   TEXT NOT NULL DEFAULT 'MTS/MTO 通用',
    planning_cycle  TEXT NOT NULL DEFAULT '周滚动 + 月度 S&OP',
    timezone        TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    as_of_date      TEXT NOT NULL DEFAULT '2026-12-07',
    active_batch_id TEXT NOT NULL DEFAULT 'B20261207-03',
    active_version  TEXT NOT NULL DEFAULT 'v1.0',
    active_sop_scene TEXT NOT NULL DEFAULT 'S1 加班扩能',
    active_aps_plan TEXT NOT NULL DEFAULT '方案C',
    updated_at      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS factories (
    factory_code TEXT PRIMARY KEY,
    factory_name TEXT NOT NULL,
    location     TEXT NOT NULL DEFAULT '',
    lines_text   TEXT NOT NULL DEFAULT '',
    planner      TEXT NOT NULL DEFAULT '',
    timezone     TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    status       TEXT NOT NULL DEFAULT '启用'
);

CREATE TABLE IF NOT EXISTS production_lines (
    line_code        TEXT PRIMARY KEY,
    line_name        TEXT NOT NULL,
    factory_code     TEXT NOT NULL,
    category         TEXT NOT NULL,
    shift_text       TEXT NOT NULL DEFAULT '',
    workdays_per_wk  INTEGER NOT NULL DEFAULT 6,
    hours_per_day    REAL NOT NULL DEFAULT 8.0,
    weekly_hours     REAL NOT NULL DEFAULT 48.0,
    std_rate         REAL NOT NULL DEFAULT 100.0,
    eff_ratio        REAL NOT NULL DEFAULT 0.95,
    net_rate         REAL NOT NULL DEFAULT 95.0,
    changeover_min   REAL NOT NULL DEFAULT 15.0,
    status           TEXT NOT NULL DEFAULT '启用',
    notes            TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS skus (
    sku_id               TEXT PRIMARY KEY,
    sku_name             TEXT NOT NULL,
    brand                TEXT NOT NULL DEFAULT '',
    category             TEXT NOT NULL,
    main_channel         TEXT NOT NULL DEFAULT '',
    second_channel       TEXT NOT NULL DEFAULT '',
    main_channel_share   REAL NOT NULL DEFAULT 1.0,
    main_line            TEXT NOT NULL,
    factory_code         TEXT NOT NULL,
    unit                 TEXT NOT NULL DEFAULT '件',
    shelf_life_days      INTEGER DEFAULT NULL,
    launch_date          TEXT NOT NULL DEFAULT '',
    demand_class         TEXT NOT NULL DEFAULT 'A-X',
    owner                TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL DEFAULT '在售',
    seasonality_amp      REAL NOT NULL DEFAULT 0.0,
    confidence_band      REAL NOT NULL DEFAULT 0.15,
    notes                TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS channels (
    channel_name TEXT PRIMARY KEY,
    description  TEXT NOT NULL DEFAULT '',
    order_trait  TEXT NOT NULL DEFAULT '',
    data_source  TEXT NOT NULL DEFAULT '',
    owner        TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS materials (
    material_id    TEXT PRIMARY KEY,
    material_name  TEXT NOT NULL,
    unit           TEXT NOT NULL DEFAULT 'kg',
    supplier       TEXT NOT NULL DEFAULT '',
    lead_time_days INTEGER NOT NULL DEFAULT 7,
    safety_stock   REAL NOT NULL DEFAULT 0.0,
    moq            REAL NOT NULL DEFAULT 0.0,
    notes          TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS bom_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id        TEXT NOT NULL,
    sku_name      TEXT NOT NULL DEFAULT '',
    material_id   TEXT NOT NULL,
    material_name TEXT NOT NULL DEFAULT '',
    unit          TEXT NOT NULL DEFAULT '',
    usage_per_unit REAL NOT NULL DEFAULT 0.0,
    scrap_rate    REAL NOT NULL DEFAULT 0.0,
    notes         TEXT NOT NULL DEFAULT '',
    UNIQUE(sku_id, material_id)
);

CREATE TABLE IF NOT EXISTS changeover_matrix (
    scenario     TEXT PRIMARY KEY,
    duration_min REAL NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    applicable   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS shifts_calendar (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    item_type    TEXT NOT NULL,
    name         TEXT NOT NULL,
    time_span    TEXT NOT NULL DEFAULT '',
    scope        TEXT NOT NULL DEFAULT '',
    overtime_ok  TEXT NOT NULL DEFAULT '否',
    status       TEXT NOT NULL DEFAULT '生效',
    notes        TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 2. 需求历史、因子、模型、预测与人工事件域
-- ============================================================================

CREATE TABLE IF NOT EXISTS sales_history (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    week_start    TEXT NOT NULL,
    week_end      TEXT NOT NULL,
    sku_id        TEXT NOT NULL,
    sku_name      TEXT NOT NULL DEFAULT '',
    category      TEXT NOT NULL DEFAULT '',
    channel       TEXT NOT NULL DEFAULT '',
    order_qty     REAL,
    raw_qty       REAL,
    clean_adj     REAL NOT NULL DEFAULT 0.0,
    actual_qty    REAL,
    stockout_days INTEGER NOT NULL DEFAULT 0,
    is_duplicate  TEXT NOT NULL DEFAULT '否',
    quality_flag  TEXT NOT NULL DEFAULT '正常',
    anomaly_note  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_sales_history_sku_wk ON sales_history(sku_id, week_start);

CREATE TABLE IF NOT EXISTS factor_pool (
    factor_name     TEXT PRIMARY KEY,
    factor_type     TEXT NOT NULL DEFAULT '外部',
    is_whitelisted  INTEGER NOT NULL DEFAULT 0,
    correlation     REAL,
    vif             REAL,
    verdict         TEXT NOT NULL DEFAULT '待观察',
    verdict_reason  TEXT NOT NULL DEFAULT '',
    verdict_date    TEXT NOT NULL DEFAULT '',
    owner           TEXT NOT NULL DEFAULT '系统',
    affected_models TEXT NOT NULL DEFAULT '',
    notes           TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS factor_values (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    week_start   TEXT NOT NULL,
    week_end     TEXT NOT NULL DEFAULT '',
    sku_id       TEXT NOT NULL,
    sku_name     TEXT NOT NULL DEFAULT '',
    factor_name  TEXT NOT NULL,
    value        REAL,
    unit         TEXT NOT NULL DEFAULT '',
    data_source  TEXT NOT NULL DEFAULT '',
    is_missing   TEXT NOT NULL DEFAULT '否',
    notes        TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_factor_values_sku ON factor_values(sku_id, factor_name, week_start);

CREATE TABLE IF NOT EXISTS factor_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    logged_at   TEXT NOT NULL,
    factor_name TEXT NOT NULL,
    correlation REAL,
    vif         REAL,
    verdict     TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    trigger_by  TEXT NOT NULL DEFAULT '自动',
    owner       TEXT NOT NULL DEFAULT '系统',
    batch_id    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS model_pool (
    model_name    TEXT PRIMARY KEY,
    model_type    TEXT NOT NULL,
    scenario      TEXT NOT NULL DEFAULT '',
    backtest_wape REAL,
    backtest_mae  REAL,
    train_time    TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT '参与赛马',
    notes         TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sku_model_selection (
    sku_id              TEXT PRIMARY KEY,
    sku_name            TEXT NOT NULL DEFAULT '',
    selected_model      TEXT NOT NULL,
    wape_baseline       REAL,
    wape_with_events    REAL,
    fva                 REAL,
    mae                 REAL,
    runner_up_model     TEXT NOT NULL DEFAULT '',
    runner_up_wape      REAL,
    selection_reason    TEXT NOT NULL DEFAULT '',
    history_weeks       INTEGER NOT NULL DEFAULT 12,
    bias_baseline       REAL,
    bias_with_events    REAL,
    degrade_note        TEXT NOT NULL DEFAULT '',
    notes               TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS forecast_baseline (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    version        TEXT NOT NULL DEFAULT 'v1.0',
    week_start     TEXT NOT NULL,
    week_end       TEXT NOT NULL,
    month_key      TEXT NOT NULL,
    sku_id         TEXT NOT NULL,
    sku_name       TEXT NOT NULL DEFAULT '',
    category       TEXT NOT NULL DEFAULT '',
    main_channel   TEXT NOT NULL DEFAULT '',
    baseline_qty   REAL NOT NULL DEFAULT 0.0,
    ci_lower       REAL NOT NULL DEFAULT 0.0,
    ci_upper       REAL NOT NULL DEFAULT 0.0,
    ci_level       TEXT NOT NULL DEFAULT '80%',
    selected_model TEXT NOT NULL DEFAULT '',
    history_weeks  INTEGER NOT NULL DEFAULT 12,
    backtest_wape  REAL,
    notes          TEXT NOT NULL DEFAULT '',
    UNIQUE(version, sku_id, week_start)
);
CREATE INDEX IF NOT EXISTS ix_forecast_baseline_ver ON forecast_baseline(version, sku_id, week_start);

CREATE TABLE IF NOT EXISTS factor_contributions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    version     TEXT NOT NULL DEFAULT '',
    week_start  TEXT NOT NULL,
    sku_id      TEXT NOT NULL,
    sku_name    TEXT NOT NULL DEFAULT '',
    factor_name TEXT NOT NULL,
    factor_type TEXT NOT NULL DEFAULT '',
    delta_qty   REAL NOT NULL DEFAULT 0.0,
    direction   TEXT NOT NULL DEFAULT '正向',
    notes       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_factor_contrib_sku_wk ON factor_contributions(sku_id, week_start);

CREATE TABLE IF NOT EXISTS demand_events (
    event_id        TEXT PRIMARY KEY,
    event_type      TEXT NOT NULL,
    sku_id          TEXT NOT NULL,
    sku_name        TEXT NOT NULL DEFAULT '',
    start_week      TEXT NOT NULL,
    end_week        TEXT NOT NULL,
    total_impact    REAL NOT NULL DEFAULT 0.0,
    owner           TEXT NOT NULL DEFAULT '计划员',
    reason          TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT '人工录入',
    status          TEXT NOT NULL DEFAULT '待审核',
    review_todo_id  TEXT NOT NULL DEFAULT '',
    ai_advice_id    TEXT NOT NULL DEFAULT '',
    notes           TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS event_weekly_impacts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id   TEXT NOT NULL,
    week_start TEXT NOT NULL,
    week_end   TEXT NOT NULL DEFAULT '',
    sku_id     TEXT NOT NULL,
    delta_qty  REAL NOT NULL DEFAULT 0.0,
    status     TEXT NOT NULL DEFAULT '待审核',
    event_type TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_event_impacts_sku_wk ON event_weekly_impacts(sku_id, week_start, status);

CREATE TABLE IF NOT EXISTS forecast_versions (
    version       TEXT PRIMARY KEY,
    batch_id      TEXT NOT NULL,
    published_at  TEXT NOT NULL,
    trigger_by    TEXT NOT NULL DEFAULT '',
    scope_text    TEXT NOT NULL DEFAULT '',
    event_count   INTEGER NOT NULL DEFAULT 0,
    baseline_wape REAL,
    adjusted_wape REAL,
    fva           REAL,
    status        TEXT NOT NULL DEFAULT '已发布',
    notes         TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS channel_distribution (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    week_start     TEXT NOT NULL,
    week_end       TEXT NOT NULL,
    channel        TEXT NOT NULL,
    covered_stores INTEGER NOT NULL DEFAULT 0,
    active_stores  INTEGER NOT NULL DEFAULT 0,
    active_rate    REAL NOT NULL DEFAULT 0.0,
    channel_inv    REAL NOT NULL DEFAULT 0.0,
    notes          TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 3. 供应、产能、库存与订单工单域
-- ============================================================================

CREATE TABLE IF NOT EXISTS line_weekly_calendar (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    factory_code        TEXT NOT NULL,
    line_code           TEXT NOT NULL,
    line_name           TEXT NOT NULL DEFAULT '',
    week_start          TEXT NOT NULL,
    week_end            TEXT NOT NULL,
    shift_text          TEXT NOT NULL DEFAULT '',
    hours_per_day       REAL NOT NULL DEFAULT 8.0,
    base_workdays       INTEGER NOT NULL DEFAULT 6,
    holiday_off_days    INTEGER NOT NULL DEFAULT 0,
    actual_workdays     INTEGER NOT NULL DEFAULT 6,
    planned_downtime_h  REAL NOT NULL DEFAULT 0.0,
    unplanned_down_h    REAL NOT NULL DEFAULT 0.0,
    available_hours     REAL NOT NULL DEFAULT 48.0,
    std_rate            REAL NOT NULL DEFAULT 100.0,
    eff_ratio           REAL NOT NULL DEFAULT 0.95,
    net_rate            REAL NOT NULL DEFAULT 95.0,
    theoretical_cap     REAL NOT NULL DEFAULT 0.0,
    effective_cap       REAL NOT NULL DEFAULT 0.0,
    month_key           TEXT NOT NULL,
    notes               TEXT NOT NULL DEFAULT '',
    UNIQUE(line_code, week_start)
);

CREATE TABLE IF NOT EXISTS downtime_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    line_code   TEXT NOT NULL,
    down_type   TEXT NOT NULL,
    start_date  TEXT NOT NULL,
    end_date    TEXT NOT NULL,
    impact_h    REAL NOT NULL DEFAULT 0.0,
    reason      TEXT NOT NULL DEFAULT '',
    is_planned  TEXT NOT NULL DEFAULT '是',
    approver    TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS material_inventory (
    material_id       TEXT PRIMARY KEY,
    material_name     TEXT NOT NULL,
    material_type     TEXT NOT NULL DEFAULT '原料',
    unit              TEXT NOT NULL DEFAULT 'kg',
    on_hand           REAL NOT NULL DEFAULT 0.0,
    safety_stock      REAL NOT NULL DEFAULT 0.0,
    in_transit        REAL NOT NULL DEFAULT 0.0,
    eta_date          TEXT NOT NULL DEFAULT '',
    lead_time_days    INTEGER NOT NULL DEFAULT 7,
    supplier          TEXT NOT NULL DEFAULT '',
    plan_week_demand  REAL NOT NULL DEFAULT 0.0,
    plan_week_gap     REAL NOT NULL DEFAULT 0.0,
    status            TEXT NOT NULL DEFAULT '充足',
    jan_gross_demand  REAL NOT NULL DEFAULT 0.0,
    jan_net_gap       REAL NOT NULL DEFAULT 0.0,
    time_risk         TEXT NOT NULL DEFAULT '',
    min_shelf_life_days INTEGER NOT NULL DEFAULT 90,
    notes             TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS finished_goods_inventory (
    sku_id         TEXT PRIMARY KEY,
    sku_name       TEXT NOT NULL DEFAULT '',
    on_hand        REAL NOT NULL DEFAULT 0.0,
    in_transit     REAL NOT NULL DEFAULT 0.0,
    safety_stock   REAL NOT NULL DEFAULT 0.0,
    avg_wk_demand  REAL NOT NULL DEFAULT 0.0,
    coverage_weeks REAL NOT NULL DEFAULT 0.0,
    min_shelf_life_days INTEGER NOT NULL DEFAULT 90,
    status         TEXT NOT NULL DEFAULT '充足',
    notes          TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sales_orders (
    order_id    TEXT PRIMARY KEY,
    customer    TEXT NOT NULL DEFAULT '',
    channel     TEXT NOT NULL DEFAULT '',
    sku_id      TEXT NOT NULL,
    sku_name    TEXT NOT NULL DEFAULT '',
    qty         REAL NOT NULL DEFAULT 0.0,
    unit        TEXT NOT NULL DEFAULT '件',
    order_date  TEXT NOT NULL DEFAULT '',
    due_date    TEXT NOT NULL DEFAULT '',
    priority    TEXT NOT NULL DEFAULT '中',
    order_type  TEXT NOT NULL DEFAULT '常规单',
    status      TEXT NOT NULL DEFAULT '待排产',
    linked_mo   TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS work_orders (
    mo_id             TEXT PRIMARY KEY,
    sku_id            TEXT NOT NULL,
    sku_name          TEXT NOT NULL DEFAULT '',
    line_code         TEXT NOT NULL,
    line_name         TEXT NOT NULL DEFAULT '',
    factory_code      TEXT NOT NULL DEFAULT '',
    plan_qty          REAL NOT NULL DEFAULT 0.0,
    plan_hours        REAL NOT NULL DEFAULT 0.0,
    setup_hours       REAL NOT NULL DEFAULT 0.25,
    net_rate          REAL NOT NULL DEFAULT 95.0,
    due_date          TEXT NOT NULL,
    priority          TEXT NOT NULL DEFAULT '中',
    is_frozen         INTEGER NOT NULL DEFAULT 0,
    kitting_status    TEXT NOT NULL DEFAULT '齐套',
    shortage_detail   TEXT NOT NULL DEFAULT '',
    mat_demand_total  REAL NOT NULL DEFAULT 0.0,
    mat_gap_total     REAL NOT NULL DEFAULT 0.0,
    max_gap_ratio     REAL NOT NULL DEFAULT 0.0,
    freeze_note       TEXT NOT NULL DEFAULT '',
    notes             TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS work_order_reports (
    mo_id         TEXT PRIMARY KEY,
    sku_id        TEXT NOT NULL,
    sku_name      TEXT NOT NULL DEFAULT '',
    line_code     TEXT NOT NULL,
    line_name     TEXT NOT NULL DEFAULT '',
    week_start    TEXT NOT NULL,
    week_end      TEXT NOT NULL,
    plan_hours    REAL NOT NULL DEFAULT 0.0,
    actual_hours  REAL NOT NULL DEFAULT 0.0,
    dev_hours     REAL NOT NULL DEFAULT 0.0,
    plan_qty      REAL NOT NULL DEFAULT 0.0,
    actual_qty    REAL NOT NULL DEFAULT 0.0,
    achieve_rate  REAL NOT NULL DEFAULT 0.0,
    dev_cause     TEXT NOT NULL DEFAULT '',
    on_time_flag  TEXT NOT NULL DEFAULT '是',
    on_time_label TEXT NOT NULL DEFAULT '准时',
    notes         TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS urgent_orders (
    insert_id      TEXT PRIMARY KEY,
    order_id       TEXT NOT NULL DEFAULT '',
    sku_id         TEXT NOT NULL,
    sku_name       TEXT NOT NULL DEFAULT '',
    qty            REAL NOT NULL DEFAULT 0.0,
    inserted_at    TEXT NOT NULL DEFAULT '',
    orig_due_date  TEXT NOT NULL DEFAULT '',
    new_due_date   TEXT NOT NULL DEFAULT '',
    affected_mos   TEXT NOT NULL DEFAULT '',
    impact_summary TEXT NOT NULL DEFAULT '',
    action_plan    TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT '待决策',
    notes          TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS deviation_causes (
    cause_code   TEXT PRIMARY KEY,
    category     TEXT NOT NULL,
    description  TEXT NOT NULL,
    occurrences  INTEGER NOT NULL DEFAULT 0,
    lost_hours   REAL NOT NULL DEFAULT 0.0,
    share        REAL NOT NULL DEFAULT 0.0,
    improvement  TEXT NOT NULL DEFAULT '',
    owner_dept   TEXT NOT NULL DEFAULT '',
    linked_mos   TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 4. S&OP 与 APS 配置/场景域
-- ============================================================================

CREATE TABLE IF NOT EXISTS sop_scenarios (
    scenario_name TEXT PRIMARY KEY,
    description   TEXT NOT NULL DEFAULT '',
    demand_qty    REAL NOT NULL DEFAULT 0.0,
    capacity_qty  REAL NOT NULL DEFAULT 0.0,
    gap_qty       REAL NOT NULL DEFAULT 0.0,
    gap_rate      REAL NOT NULL DEFAULT 0.0,
    key_change    TEXT NOT NULL DEFAULT '',
    conclusion    TEXT NOT NULL DEFAULT '',
    extra_cost    REAL NOT NULL DEFAULT 0.0,
    est_otd       REAL NOT NULL DEFAULT 0.0,
    is_selected   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sop_advices (
    advice_id   TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '',
    gain_text   TEXT NOT NULL DEFAULT '',
    cost_text   TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT '待采纳',
    adopted_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS aps_constraints (
    item_name    TEXT PRIMARY KEY,
    item_type    TEXT NOT NULL DEFAULT '硬约束',
    value_num    REAL NOT NULL DEFAULT 0.0,
    unit         TEXT NOT NULL DEFAULT '',
    description  TEXT NOT NULL DEFAULT '',
    is_editable  INTEGER NOT NULL DEFAULT 1,
    is_enabled   INTEGER NOT NULL DEFAULT 1,
    impact_note  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS whatif_options (
    option_name     TEXT PRIMARY KEY,
    insert_id       TEXT NOT NULL DEFAULT '',
    description     TEXT NOT NULL DEFAULT '',
    due_impact      TEXT NOT NULL DEFAULT '',
    cost_impact     REAL NOT NULL DEFAULT 0.0,
    material_impact TEXT NOT NULL DEFAULT '',
    recommendation  TEXT NOT NULL DEFAULT '',
    conclusion      TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 5. 审核待办、规则知识库、SKU 画像档案室与数据源域
-- ============================================================================

CREATE TABLE IF NOT EXISTS review_todos (
    todo_id       TEXT PRIMARY KEY,
    todo_type     TEXT NOT NULL,
    title         TEXT NOT NULL,
    linked_obj    TEXT NOT NULL DEFAULT '',
    priority      TEXT NOT NULL DEFAULT '中',
    submitter     TEXT NOT NULL DEFAULT '',
    submitted_at  TEXT NOT NULL DEFAULT '',
    ai_advice     TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT '待审核',
    handler       TEXT NOT NULL DEFAULT '',
    handled_at    TEXT NOT NULL DEFAULT '',
    conclusion    TEXT NOT NULL DEFAULT '',
    feedback_rule TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS knowledge_rules (
    rule_id     TEXT PRIMARY KEY,
    category    TEXT NOT NULL,
    description TEXT NOT NULL,
    condition   TEXT NOT NULL DEFAULT '',
    action      TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT '系统内置',
    created_at  TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT '生效',
    hit_count   INTEGER NOT NULL DEFAULT 0,
    notes       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sku_profiles (
    profile_id       TEXT NOT NULL,
    sku_id           TEXT NOT NULL,
    profile_version  INTEGER NOT NULL,
    batch_id         TEXT NOT NULL DEFAULT '',
    facts_json       TEXT NOT NULL DEFAULT '{}',
    ai_summary       TEXT NOT NULL DEFAULT '',
    manual_notes     TEXT NOT NULL DEFAULT '',
    risk_explanation TEXT NOT NULL DEFAULT '',
    tags_json        TEXT NOT NULL DEFAULT '[]',
    review_status    TEXT NOT NULL DEFAULT 'unseen',
    human_verified   INTEGER NOT NULL DEFAULT 0,
    generated_by     TEXT NOT NULL DEFAULT 'deterministic',
    generated_at     TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (profile_id, profile_version)
);
CREATE INDEX IF NOT EXISTS ix_sku_profiles_sku ON sku_profiles(sku_id, profile_version DESC);

CREATE TABLE IF NOT EXISTS sku_profile_revisions (
    revision_id      TEXT PRIMARY KEY,
    profile_id       TEXT NOT NULL,
    sku_id           TEXT NOT NULL,
    profile_version  INTEGER NOT NULL,
    field_name       TEXT NOT NULL,
    old_value        TEXT NOT NULL DEFAULT '',
    new_value        TEXT NOT NULL DEFAULT '',
    actor            TEXT NOT NULL DEFAULT '计划员',
    reason           TEXT NOT NULL DEFAULT '',
    knowledge_status TEXT NOT NULL DEFAULT 'approved',
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS data_sources (
    source_name TEXT PRIMARY KEY,
    source_type TEXT NOT NULL DEFAULT '',
    mode        TEXT NOT NULL DEFAULT '',
    frequency   TEXT NOT NULL DEFAULT '',
    last_sync   TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT '正常',
    owner       TEXT NOT NULL DEFAULT '',
    is_enabled  INTEGER NOT NULL DEFAULT 1,
    notes       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS io_configs (
    config_name TEXT PRIMARY KEY,
    io_type     TEXT NOT NULL,
    mode        TEXT NOT NULL DEFAULT '',
    file_format TEXT NOT NULL DEFAULT '',
    scope_text  TEXT NOT NULL DEFAULT '',
    schedule    TEXT NOT NULL DEFAULT '',
    target      TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT '启用',
    notes       TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 6. 批次流水线、清洗日志、变更审计与 AI 编排台账域
-- ============================================================================

CREATE TABLE IF NOT EXISTS cleaning_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id   TEXT NOT NULL,
    step_name  TEXT NOT NULL,
    target_obj TEXT NOT NULL DEFAULT '',
    rule_name  TEXT NOT NULL DEFAULT '',
    row_count  INTEGER NOT NULL DEFAULT 0,
    before_val TEXT NOT NULL DEFAULT '',
    after_val  TEXT NOT NULL DEFAULT '',
    adj_val    TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT '已处理',
    logged_at  TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS pipeline_batches (
    batch_id    TEXT PRIMARY KEY,
    batch_type  TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    ended_at    TEXT NOT NULL DEFAULT '',
    duration    TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT '成功',
    input_desc  TEXT NOT NULL DEFAULT '',
    output_desc TEXT NOT NULL DEFAULT '',
    anomaly_cnt INTEGER NOT NULL DEFAULT 0,
    notes       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS pipeline_steps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id    TEXT NOT NULL,
    step_no     INTEGER NOT NULL,
    step_name   TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT '成功',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    input_rows  INTEGER NOT NULL DEFAULT 0,
    output_rows INTEGER NOT NULL DEFAULT 0,
    anomaly_msg TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    logged_at       TEXT NOT NULL,
    actor           TEXT NOT NULL,
    action_type     TEXT NOT NULL,
    target_obj      TEXT NOT NULL,
    before_val      TEXT NOT NULL DEFAULT '',
    after_val       TEXT NOT NULL DEFAULT '',
    approval_status TEXT NOT NULL DEFAULT '已生效',
    notes           TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS agent_runs (
    plan_id     TEXT PRIMARY KEY,
    question    TEXT NOT NULL,
    context_json TEXT NOT NULL DEFAULT '{}',
    mode        TEXT NOT NULL DEFAULT 'local_fallback',
    status      TEXT NOT NULL DEFAULT 'done',
    answer_json TEXT NOT NULL DEFAULT '{}',
    elapsed_ms  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_actions (
    action_id       TEXT PRIMARY KEY,
    plan_id         TEXT NOT NULL,
    step_index      INTEGER NOT NULL,
    tool_name       TEXT NOT NULL,
    args_json       TEXT NOT NULL DEFAULT '{}',
    input_hash      TEXT NOT NULL DEFAULT '',
    output_summary  TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'ok',
    error_code      TEXT NOT NULL DEFAULT '',
    retries         INTEGER NOT NULL DEFAULT 0,
    elapsed_ms      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);

-- ============================================================================
-- 7. 大模型运行配置与 AI 异构数据接入编排域
-- ============================================================================

CREATE TABLE IF NOT EXISTS llm_config (
    id               INTEGER PRIMARY KEY CHECK (id = 1),
    provider_preset  TEXT NOT NULL DEFAULT 'deepseek',
    base_url         TEXT NOT NULL DEFAULT '',
    api_key          TEXT NOT NULL DEFAULT '',
    model            TEXT NOT NULL DEFAULT '',
    temperature      REAL NOT NULL DEFAULT 0.1,
    enabled          INTEGER NOT NULL DEFAULT 1,
    last_test_status TEXT NOT NULL DEFAULT '',
    last_test_at     TEXT NOT NULL DEFAULT '',
    updated_at       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ingestion_recipes (
    recipe_id          TEXT PRIMARY KEY,
    recipe_name        TEXT NOT NULL,
    header_fingerprint TEXT NOT NULL UNIQUE,
    target_table       TEXT NOT NULL,
    mapping_json       TEXT NOT NULL DEFAULT '{}',
    granularity        TEXT NOT NULL DEFAULT 'weekly',
    unit_rules_json    TEXT NOT NULL DEFAULT '{}',
    created_by         TEXT NOT NULL DEFAULT '计划员',
    hit_count          INTEGER NOT NULL DEFAULT 1,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingestion_jobs (
    job_id             TEXT PRIMARY KEY,
    filename           TEXT NOT NULL,
    sheet_name         TEXT NOT NULL DEFAULT '',
    header_fingerprint TEXT NOT NULL DEFAULT '',
    detected_table     TEXT NOT NULL DEFAULT 'sales_history',
    confidence         REAL NOT NULL DEFAULT 0.0,
    granularity        TEXT NOT NULL DEFAULT 'weekly',
    status             TEXT NOT NULL DEFAULT 'preview',
    plan_json          TEXT NOT NULL DEFAULT '{}',
    raw_rows_json      TEXT NOT NULL DEFAULT '[]',
    exceptions_json    TEXT NOT NULL DEFAULT '[]',
    recipe_id          TEXT NOT NULL DEFAULT '',
    ai_mode            TEXT NOT NULL DEFAULT 'local_heuristic',
    created_at         TEXT NOT NULL,
    committed_at       TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 8. 有限排产可配置编排层、剧本与待审草案域
-- ============================================================================

CREATE TABLE IF NOT EXISTS aps_orchestration_operators (
    op_id        TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    stage        TEXT NOT NULL,
    description  TEXT NOT NULL,
    is_enabled   INTEGER NOT NULL DEFAULT 1,
    is_locked    INTEGER NOT NULL DEFAULT 0,
    seq_order    INTEGER NOT NULL DEFAULT 10,
    params_json  TEXT NOT NULL DEFAULT '{}',
    kb_binding   TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS aps_playbooks (
    playbook_id             TEXT PRIMARY KEY,
    name                    TEXT NOT NULL,
    description             TEXT NOT NULL DEFAULT '',
    is_builtin              INTEGER NOT NULL DEFAULT 0,
    operator_overrides_json TEXT NOT NULL DEFAULT '{}',
    created_by              TEXT NOT NULL DEFAULT '系统预置',
    created_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS aps_draft_runs (
    draft_id           TEXT PRIMARY KEY,
    version_no         INTEGER NOT NULL DEFAULT 1,
    parent_draft_id    TEXT NOT NULL DEFAULT '',
    factory            TEXT NOT NULL DEFAULT 'all',
    playbook_id        TEXT NOT NULL DEFAULT '',
    playbook_name      TEXT NOT NULL DEFAULT '',
    user_intent        TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT '待人工审核',
    ai_mode            TEXT NOT NULL DEFAULT 'deterministic',
    operator_plan_json TEXT NOT NULL DEFAULT '{}',
    matched_rules_json TEXT NOT NULL DEFAULT '[]',
    trace_json         TEXT NOT NULL DEFAULT '[]',
    shadow_diff_json   TEXT NOT NULL DEFAULT '{}',
    result_plan_json   TEXT NOT NULL DEFAULT '{}',
    review_feedback    TEXT NOT NULL DEFAULT '',
    created_kb_rule_id TEXT NOT NULL DEFAULT '',
    reviewed_by        TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL DEFAULT '',
    reviewed_at        TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 9. 需求预测可配置编排层、剧本与待审草案域
-- ============================================================================

CREATE TABLE IF NOT EXISTS demand_orchestration_operators (
    op_id        TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    stage        TEXT NOT NULL,
    description  TEXT NOT NULL,
    is_enabled   INTEGER NOT NULL DEFAULT 1,
    is_locked    INTEGER NOT NULL DEFAULT 0,
    seq_order    INTEGER NOT NULL DEFAULT 10,
    params_json  TEXT NOT NULL DEFAULT '{}',
    kb_binding   TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS demand_playbooks (
    playbook_id             TEXT PRIMARY KEY,
    name                    TEXT NOT NULL,
    description             TEXT NOT NULL DEFAULT '',
    is_builtin              INTEGER NOT NULL DEFAULT 0,
    operator_overrides_json TEXT NOT NULL DEFAULT '{}',
    created_by              TEXT NOT NULL DEFAULT '系统预置',
    created_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS demand_draft_runs (
    draft_id           TEXT PRIMARY KEY,
    version_no         INTEGER NOT NULL DEFAULT 1,
    parent_draft_id    TEXT NOT NULL DEFAULT '',
    factory            TEXT NOT NULL DEFAULT 'all',
    playbook_id        TEXT NOT NULL DEFAULT '',
    playbook_name      TEXT NOT NULL DEFAULT '',
    user_intent        TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT '待人工审核',
    ai_mode            TEXT NOT NULL DEFAULT 'deterministic',
    operator_plan_json TEXT NOT NULL DEFAULT '{}',
    matched_rules_json TEXT NOT NULL DEFAULT '[]',
    trace_json         TEXT NOT NULL DEFAULT '[]',
    shadow_diff_json   TEXT NOT NULL DEFAULT '{}',
    result_summary_json TEXT NOT NULL DEFAULT '{}',
    published_version  TEXT NOT NULL DEFAULT '',
    review_feedback    TEXT NOT NULL DEFAULT '',
    created_kb_rule_id TEXT NOT NULL DEFAULT '',
    reviewed_by        TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL DEFAULT '',
    reviewed_at        TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 10. 分级自治策略、企业规则文档自动配置、全局追问收口（含角色域）与定时调度域
-- ============================================================================

CREATE TABLE IF NOT EXISTS autonomy_policy (
    id                         INTEGER PRIMARY KEY CHECK (id = 1),
    autonomy_mode              TEXT NOT NULL DEFAULT 'branch_confirm',
    auto_clean_low_risk        INTEGER NOT NULL DEFAULT 1,
    max_demand_total_delta_pct REAL NOT NULL DEFAULT 10.0,
    max_aps_ot_cost_increase   REAL NOT NULL DEFAULT 3000.0,
    auto_adopt_clean_factors   INTEGER NOT NULL DEFAULT 1,
    auto_merge_delay_minutes   INTEGER NOT NULL DEFAULT 120,
    auto_merge_clock_mode      TEXT NOT NULL DEFAULT 'work_hours_only',
    auto_merge_work_start      TEXT NOT NULL DEFAULT '08:30',
    auto_merge_work_end        TEXT NOT NULL DEFAULT '18:00',
    auto_merge_risk_ceiling    TEXT NOT NULL DEFAULT 'low_only',
    revert_window_hours        INTEGER NOT NULL DEFAULT 48,
    max_auto_merges_per_day    INTEGER NOT NULL DEFAULT 3,
    trust_window_days          INTEGER NOT NULL DEFAULT 14,
    trust_min_samples          INTEGER NOT NULL DEFAULT 10,
    trust_adoption_threshold   REAL NOT NULL DEFAULT 0.90,
    updated_at                 TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS rule_doc_imports (
    import_id            TEXT PRIMARY KEY,
    filename             TEXT NOT NULL,
    doc_excerpt          TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL DEFAULT '待确认',
    ai_mode              TEXT NOT NULL DEFAULT 'deterministic',
    extracted_rules_json TEXT NOT NULL DEFAULT '[]',
    config_patches_json  TEXT NOT NULL DEFAULT '{}',
    clarifications_json  TEXT NOT NULL DEFAULT '[]',
    applied_summary      TEXT NOT NULL DEFAULT '',
    created_at           TEXT NOT NULL DEFAULT '',
    applied_at           TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ai_clarifications (
    clarification_id   TEXT PRIMARY KEY,
    domain             TEXT NOT NULL,
    owner_role         TEXT NOT NULL DEFAULT '需求计划员',
    severity           TEXT NOT NULL DEFAULT '中',
    question           TEXT NOT NULL,
    context_detail     TEXT NOT NULL DEFAULT '',
    options_json       TEXT NOT NULL DEFAULT '[]',
    recommended_option TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT '待回答',
    answer_value       TEXT NOT NULL DEFAULT '',
    created_kb_rule_id TEXT NOT NULL DEFAULT '',
    source_ref         TEXT NOT NULL DEFAULT '',
    branch_id          TEXT NOT NULL DEFAULT '',
    impact_json        TEXT NOT NULL DEFAULT '{}',
    auto_option        TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL DEFAULT '',
    answered_at        TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_clar_status_role ON ai_clarifications(status, owner_role);

CREATE TABLE IF NOT EXISTS auto_plan_schedule (
    id                               INTEGER PRIMARY KEY CHECK (id = 1),
    is_enabled                       INTEGER NOT NULL DEFAULT 1,
    cadence                          TEXT NOT NULL DEFAULT 'daily',
    run_weekday                      INTEGER NOT NULL DEFAULT 0,
    run_time                         TEXT NOT NULL DEFAULT '06:30',
    run_times_json                   TEXT NOT NULL DEFAULT '["06:30"]',
    run_weekdays_json                TEXT NOT NULL DEFAULT '[1,2,3,4,5]',
    timezone                         TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    interval_hours                   INTEGER NOT NULL DEFAULT 24,
    factory                          TEXT NOT NULL DEFAULT 'all',
    notify_mode                      TEXT NOT NULL DEFAULT 'scheduled_window',
    notify_time                      TEXT NOT NULL DEFAULT '08:30',
    quiet_hours_start                TEXT NOT NULL DEFAULT '22:00',
    quiet_hours_end                  TEXT NOT NULL DEFAULT '08:00',
    notify_channels_json             TEXT NOT NULL DEFAULT '["in_app"]',
    remind_before_auto_merge_minutes INTEGER NOT NULL DEFAULT 30,
    escalate_after_minutes           INTEGER NOT NULL DEFAULT 180,
    escalate_target_role             TEXT NOT NULL DEFAULT '管理层',
    last_run_at                      TEXT NOT NULL DEFAULT '',
    next_run_at                      TEXT NOT NULL DEFAULT '',
    last_run_id                      TEXT NOT NULL DEFAULT '',
    updated_at                       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS auto_plan_runs (
    run_id                 TEXT PRIMARY KEY,
    trigger_source         TEXT NOT NULL DEFAULT '手动一键',
    autonomy_mode          TEXT NOT NULL DEFAULT 'branch_confirm',
    factory                TEXT NOT NULL DEFAULT 'all',
    status                 TEXT NOT NULL DEFAULT '已完成',
    steps_summary_json     TEXT NOT NULL DEFAULT '[]',
    auto_executed_count    INTEGER NOT NULL DEFAULT 0,
    exceptions_count       INTEGER NOT NULL DEFAULT 0,
    clarifications_created INTEGER NOT NULL DEFAULT 0,
    elapsed_ms             INTEGER NOT NULL DEFAULT 0,
    branch_id              TEXT NOT NULL DEFAULT '',
    impact_json            TEXT NOT NULL DEFAULT '{}',
    merged_version_id      TEXT NOT NULL DEFAULT '',
    created_at             TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS plan_branches (
    branch_id             TEXT PRIMARY KEY,
    parent_branch_id      TEXT NOT NULL DEFAULT 'main',
    base_version_id       TEXT NOT NULL DEFAULT '',
    kind                  TEXT NOT NULL,
    source                TEXT NOT NULL DEFAULT 'planner',
    status                TEXT NOT NULL DEFAULT 'awaiting_confirm',
    risk_level            TEXT NOT NULL DEFAULT 'low',
    owner_role            TEXT NOT NULL DEFAULT '需求计划员',
    title                 TEXT NOT NULL,
    trigger_reason        TEXT NOT NULL DEFAULT '',
    payload_json          TEXT NOT NULL DEFAULT '{}',
    options_json          TEXT NOT NULL DEFAULT '[]',
    chosen_option         TEXT NOT NULL DEFAULT '',
    impact_json           TEXT NOT NULL DEFAULT '{}',
    diff_summary_json     TEXT NOT NULL DEFAULT '{}',
    snapshot_id           TEXT NOT NULL DEFAULT '',
    merged_version_id     TEXT NOT NULL DEFAULT '',
    auto_merge_paused     INTEGER NOT NULL DEFAULT 0,
    notify_at             TEXT NOT NULL DEFAULT '',
    notified_at           TEXT NOT NULL DEFAULT '',
    pre_merge_reminded_at TEXT NOT NULL DEFAULT '',
    auto_merge_at         TEXT NOT NULL DEFAULT '',
    escalate_at           TEXT NOT NULL DEFAULT '',
    escalated_at          TEXT NOT NULL DEFAULT '',
    actor                 TEXT NOT NULL DEFAULT '',
    trace_id              TEXT NOT NULL DEFAULT '',
    created_at            TEXT NOT NULL DEFAULT '',
    merged_at             TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_plan_branches_status_created ON plan_branches(status, created_at DESC);

CREATE TABLE IF NOT EXISTS autonomy_rules (
    decision_type             TEXT PRIMARY KEY,
    max_demand_delta_pct      REAL NOT NULL DEFAULT 10.0,
    max_ot_cost_increase      REAL NOT NULL DEFAULT 3000.0,
    max_inventory_value_delta REAL NOT NULL DEFAULT 150000.0,
    max_waste_cost_delta      REAL NOT NULL DEFAULT 20000.0,
    owner_role                TEXT NOT NULL DEFAULT '需求计划员',
    delegate_role             TEXT NOT NULL DEFAULT '',
    enabled                   INTEGER NOT NULL DEFAULT 1,
    updated_at                TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS decision_outcomes (
    outcome_id          TEXT PRIMARY KEY,
    branch_id           TEXT NOT NULL DEFAULT '',
    decision_type       TEXT NOT NULL DEFAULT '',
    action              TEXT NOT NULL,
    recommended_option  TEXT NOT NULL DEFAULT '',
    chosen_option       TEXT NOT NULL DEFAULT '',
    adopted_recommended INTEGER NOT NULL DEFAULT 1,
    reason              TEXT NOT NULL DEFAULT '',
    kb_rule_id          TEXT NOT NULL DEFAULT '',
    rating              TEXT NOT NULL DEFAULT '',
    rating_note         TEXT NOT NULL DEFAULT '',
    actor               TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL DEFAULT '',
    rated_at            TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_decision_outcomes_created ON decision_outcomes(created_at DESC);

-- ============================================================================
-- 11. 12步可配置数据清洗算子、行业清洗剧本与 AI 诊断草案域
-- ============================================================================

CREATE TABLE IF NOT EXISTS cleaning_operators (
    op_id        TEXT PRIMARY KEY,
    step_no      INTEGER NOT NULL,
    name         TEXT NOT NULL,
    stage        TEXT NOT NULL,
    description  TEXT NOT NULL,
    is_enabled   INTEGER NOT NULL DEFAULT 1,
    is_locked    INTEGER NOT NULL DEFAULT 0,
    params_json  TEXT NOT NULL DEFAULT '{}',
    kb_binding   TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS cleaning_playbooks (
    playbook_id             TEXT PRIMARY KEY,
    name                    TEXT NOT NULL,
    industry                TEXT NOT NULL DEFAULT '通用制造',
    description             TEXT NOT NULL DEFAULT '',
    is_builtin              INTEGER NOT NULL DEFAULT 0,
    operator_overrides_json TEXT NOT NULL DEFAULT '{}',
    created_by              TEXT NOT NULL DEFAULT '系统预置',
    created_at              TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS cleaning_draft_runs (
    draft_id               TEXT PRIMARY KEY,
    version_no             INTEGER NOT NULL DEFAULT 1,
    playbook_id            TEXT NOT NULL DEFAULT '',
    playbook_name          TEXT NOT NULL DEFAULT '',
    user_intent            TEXT NOT NULL DEFAULT '',
    status                 TEXT NOT NULL DEFAULT '待人工审核',
    autonomy_verdict       TEXT NOT NULL DEFAULT 'needs_review',
    exception_reasons_json TEXT NOT NULL DEFAULT '[]',
    ai_mode                TEXT NOT NULL DEFAULT 'deterministic',
    profile_report_json    TEXT NOT NULL DEFAULT '{}',
    selected_steps_json    TEXT NOT NULL DEFAULT '[]',
    skipped_steps_json     TEXT NOT NULL DEFAULT '[]',
    shadow_diff_json       TEXT NOT NULL DEFAULT '{}',
    preview_changes_json   TEXT NOT NULL DEFAULT '[]',
    review_feedback        TEXT NOT NULL DEFAULT '',
    created_kb_rule_id     TEXT NOT NULL DEFAULT '',
    created_at             TEXT NOT NULL DEFAULT '',
    applied_at             TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 12. 企业自助因子工坊与分品类滞后/非线性筛选域
-- ============================================================================

CREATE TABLE IF NOT EXISTS factor_definitions (
    factor_id                  TEXT PRIMARY KEY,
    factor_name                TEXT NOT NULL UNIQUE,
    factor_type                TEXT NOT NULL DEFAULT '衍生',
    source_mode                TEXT NOT NULL DEFAULT 'auto_derived',
    future_availability        TEXT NOT NULL DEFAULT 'known_future',
    applicable_categories_json TEXT NOT NULL DEFAULT '["all"]',
    lag_weeks                  INTEGER NOT NULL DEFAULT 0,
    corr_threshold             REAL NOT NULL DEFAULT 0.30,
    vif_threshold              REAL NOT NULL DEFAULT 5.0,
    formula_spec_json          TEXT NOT NULL DEFAULT '{}',
    description                TEXT NOT NULL DEFAULT '',
    is_enabled                 INTEGER NOT NULL DEFAULT 1,
    is_builtin                 INTEGER NOT NULL DEFAULT 0,
    owner                      TEXT NOT NULL DEFAULT '计划员',
    updated_at                 TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS factor_category_scores (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id            TEXT NOT NULL,
    factor_name         TEXT NOT NULL,
    category            TEXT NOT NULL,
    pearson_r           REAL,
    spearman_rho        REAL,
    best_lag_weeks      INTEGER NOT NULL DEFAULT 0,
    lag_r               REAL,
    vif                 REAL,
    future_availability TEXT NOT NULL DEFAULT 'known_future',
    verdict             TEXT NOT NULL DEFAULT '入池',
    is_whitelisted      INTEGER NOT NULL DEFAULT 1,
    reason              TEXT NOT NULL DEFAULT '',
    scored_at           TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_fcs_factor_cat ON factor_category_scores(factor_name, category);

-- ============================================================================
-- 13. 全厂唯一生效排程表、操作回滚快照与轻量本地角色账号域
-- ============================================================================

CREATE TABLE IF NOT EXISTS active_aps_meta (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    source_draft_id   TEXT NOT NULL DEFAULT '',
    plan_id           TEXT NOT NULL DEFAULT '方案C',
    strategy          TEXT NOT NULL DEFAULT '',
    horizon_days      INTEGER NOT NULL DEFAULT 14,
    otd_pct           REAL NOT NULL DEFAULT 0.0,
    setup_hours       REAL NOT NULL DEFAULT 0.0,
    cip_hours         REAL NOT NULL DEFAULT 0.0,
    overtime_cost     REAL NOT NULL DEFAULT 0.0,
    load_pct          REAL NOT NULL DEFAULT 0.0,
    approved_by       TEXT NOT NULL DEFAULT '',
    approved_at       TEXT NOT NULL DEFAULT '',
    summary_json      TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS active_aps_schedule (
    mo_id             TEXT PRIMARY KEY,
    sku_id            TEXT NOT NULL,
    sku_name          TEXT NOT NULL DEFAULT '',
    category          TEXT NOT NULL DEFAULT '',
    line_code         TEXT NOT NULL,
    line_name         TEXT NOT NULL DEFAULT '',
    factory_code      TEXT NOT NULL DEFAULT '',
    plan_qty          REAL NOT NULL DEFAULT 0.0,
    plan_hours        REAL NOT NULL DEFAULT 0.0,
    setup_hours       REAL NOT NULL DEFAULT 0.0,
    setup_type        TEXT NOT NULL DEFAULT '',
    start_date        TEXT NOT NULL DEFAULT '',
    end_date          TEXT NOT NULL DEFAULT '',
    due_date          TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL DEFAULT '已排产',
    on_time           INTEGER NOT NULL DEFAULT 1,
    is_frozen         INTEGER NOT NULL DEFAULT 0,
    rerouted_from     TEXT NOT NULL DEFAULT '',
    atp_unlocked      INTEGER NOT NULL DEFAULT 0,
    material_eta_date TEXT NOT NULL DEFAULT '',
    item_json         TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS operation_snapshots (
    snapshot_id    TEXT PRIMARY KEY,
    domain         TEXT NOT NULL,
    action_label   TEXT NOT NULL,
    target_ref     TEXT NOT NULL DEFAULT '',
    payload_json   TEXT NOT NULL DEFAULT '{}',
    status         TEXT NOT NULL DEFAULT '可回滚',
    actor          TEXT NOT NULL DEFAULT '系统',
    version_name   TEXT NOT NULL DEFAULT '',
    module_type    TEXT NOT NULL DEFAULT 'aps',
    note           TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL DEFAULT '',
    rolled_back_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS local_users (
    user_id       TEXT PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    display_name  TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT '计划主管',
    password_hash TEXT NOT NULL DEFAULT '',
    is_active            INTEGER NOT NULL DEFAULT 1,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    token_version        INTEGER NOT NULL DEFAULT 1,
    factory_scope        TEXT NOT NULL DEFAULT 'all',
    created_at    TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 14. 多工序工艺路线、SKU 非对称换线矩阵与外部 ERP/MES 双向连接器域
-- ============================================================================

CREATE TABLE IF NOT EXISTS routing_operations (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id           TEXT NOT NULL,
    op_seq           INTEGER NOT NULL,
    op_name          TEXT NOT NULL,
    line_code        TEXT NOT NULL,
    std_rate         REAL NOT NULL DEFAULT 100.0,
    wait_after_hours REAL NOT NULL DEFAULT 0.5,
    notes            TEXT NOT NULL DEFAULT '',
    UNIQUE(sku_id, op_seq)
);

CREATE TABLE IF NOT EXISTS sku_changeover_matrix (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    line_code    TEXT NOT NULL DEFAULT 'ALL',
    from_tag     TEXT NOT NULL,
    to_tag       TEXT NOT NULL,
    duration_min REAL NOT NULL DEFAULT 15.0,
    needs_cip    INTEGER NOT NULL DEFAULT 0,
    notes        TEXT NOT NULL DEFAULT '',
    UNIQUE(line_code, from_tag, to_tag)
);

CREATE TABLE IF NOT EXISTS external_connectors (
    connector_id     TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    system_type      TEXT NOT NULL DEFAULT 'Webhook',
    direction        TEXT NOT NULL DEFAULT 'push',
    endpoint_url     TEXT NOT NULL DEFAULT '',
    auth_header_enc  TEXT NOT NULL DEFAULT '',
    target_table     TEXT NOT NULL DEFAULT 'active_aps_schedule',
    schedule_cron    TEXT NOT NULL DEFAULT 'manual',
    is_enabled       INTEGER NOT NULL DEFAULT 1,
    last_sync_at     TEXT NOT NULL DEFAULT '',
    last_status      TEXT NOT NULL DEFAULT '就绪',
    created_at       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS connector_sync_logs (
    log_id        TEXT PRIMARY KEY,
    connector_id  TEXT NOT NULL,
    direction     TEXT NOT NULL,
    mode          TEXT NOT NULL DEFAULT 'dry_run',
    row_count     INTEGER NOT NULL DEFAULT 0,
    http_status   INTEGER NOT NULL DEFAULT 200,
    status        TEXT NOT NULL DEFAULT '成功',
    payload_sample TEXT NOT NULL DEFAULT '',
    error_msg     TEXT NOT NULL DEFAULT '',
    elapsed_ms    INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 15. 中大厂生产级基础设施：跨进程键值状态、异步重算任务队列与 ERP/MES 可靠投递发件箱
-- ============================================================================

CREATE TABLE IF NOT EXISTS system_kv (
    k          TEXT PRIMARY KEY,
    val        TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS async_jobs (
    job_id       TEXT PRIMARY KEY,
    job_type     TEXT NOT NULL,
    title        TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'pending',
    progress_pct INTEGER NOT NULL DEFAULT 0,
    stage_label  TEXT NOT NULL DEFAULT '排队中',
    actor        TEXT NOT NULL DEFAULT '计划员',
    payload_json TEXT NOT NULL DEFAULT '{}',
    result_json  TEXT NOT NULL DEFAULT '{}',
    error_msg    TEXT NOT NULL DEFAULT '',
    elapsed_ms   INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT '',
    finished_at  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_async_jobs_status_time ON async_jobs(status, created_at);

CREATE TABLE IF NOT EXISTS connector_outbox (
    outbox_id       TEXT PRIMARY KEY,
    connector_id    TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload_json    TEXT NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'pending',
    retry_count     INTEGER NOT NULL DEFAULT 0,
    max_retries     INTEGER NOT NULL DEFAULT 5,
    next_retry_at   TEXT NOT NULL DEFAULT '',
    last_http_code  INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL DEFAULT '',
    delivered_at    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_outbox_status_retry ON connector_outbox(status, next_retry_at);

-- ============================================================================
-- 16. 四大支柱升级：知识库切片溯源、跨系统主数据映射(MDM)、指标口径字典与全链路 Trace Span 树
-- ============================================================================

CREATE TABLE IF NOT EXISTS kb_chunks (
    chunk_id       TEXT PRIMARY KEY,
    doc_id         TEXT NOT NULL,
    filename       TEXT NOT NULL,
    section_title  TEXT NOT NULL DEFAULT '',
    page_no        INTEGER NOT NULL DEFAULT 1,
    chunk_index    INTEGER NOT NULL DEFAULT 0,
    content        TEXT NOT NULL,
    keywords       TEXT NOT NULL DEFAULT '',
    embedding_json TEXT NOT NULL DEFAULT '[]',
    created_at     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc ON kb_chunks(doc_id, chunk_index);

CREATE TABLE IF NOT EXISTS entity_id_mapping (
    mapping_id      TEXT PRIMARY KEY,
    entity_type     TEXT NOT NULL,
    internal_id     TEXT NOT NULL,
    external_system TEXT NOT NULL,
    external_code   TEXT NOT NULL,
    external_name   TEXT NOT NULL DEFAULT '',
    confidence      REAL NOT NULL DEFAULT 1.0,
    updated_at      TEXT NOT NULL DEFAULT '',
    UNIQUE(entity_type, external_system, external_code)
);
CREATE INDEX IF NOT EXISTS idx_mdm_internal ON entity_id_mapping(entity_type, internal_id);

CREATE TABLE IF NOT EXISTS metric_catalog (
    metric_code   TEXT PRIMARY KEY,
    metric_name   TEXT NOT NULL,
    domain        TEXT NOT NULL,
    formula_text  TEXT NOT NULL,
    unit          TEXT NOT NULL DEFAULT '',
    source_tables TEXT NOT NULL DEFAULT '',
    owner_role    TEXT NOT NULL DEFAULT '计划主管',
    notes         TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS trace_spans (
    span_id         TEXT PRIMARY KEY,
    trace_id        TEXT NOT NULL,
    parent_span_id  TEXT NOT NULL DEFAULT '',
    span_kind       TEXT NOT NULL,
    name            TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'ok',
    started_at      TEXT NOT NULL DEFAULT '',
    elapsed_ms      INTEGER NOT NULL DEFAULT 0,
    attributes_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_trace_spans_trace ON trace_spans(trace_id, started_at);

CREATE TABLE IF NOT EXISTS external_kb_sources (
    source_id              TEXT PRIMARY KEY,
    name                   TEXT NOT NULL,
    protocol               TEXT NOT NULL DEFAULT 'mock_sandbox',
    endpoint_url           TEXT NOT NULL DEFAULT '',
    auth_header_enc        TEXT NOT NULL DEFAULT '',
    mcp_search_tool        TEXT NOT NULL DEFAULT 'kb_search',
    mcp_changes_tool       TEXT NOT NULL DEFAULT 'kb_list_changes',
    allowed_domains_json   TEXT NOT NULL DEFAULT '["供应链","生产工艺","计划PMC","质量SOP","采购","销售促销"]',
    min_authority          TEXT NOT NULL DEFAULT 'L2',
    fallback_rrf_threshold REAL NOT NULL DEFAULT 0.025,
    auto_distill_enabled   INTEGER NOT NULL DEFAULT 1,
    is_enabled             INTEGER NOT NULL DEFAULT 1,
    last_cursor            TEXT NOT NULL DEFAULT '',
    last_sync_at           TEXT NOT NULL DEFAULT '',
    last_status            TEXT NOT NULL DEFAULT '就绪(仿真预留)',
    updated_at             TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 双层治理中心（V3.0）：每日账实核对 / 脏数据隔离 / 三速时钟 / 影子试运行 / 单位换算留痕 / 统一变更单
-- ============================================================================

CREATE TABLE IF NOT EXISTS gov_wms_stock (
    sku_id         TEXT PRIMARY KEY,
    wms_qty        REAL NOT NULL DEFAULT 0,
    warehouse_code TEXT NOT NULL DEFAULT '',
    counted_at     TEXT NOT NULL DEFAULT '',
    source         TEXT NOT NULL DEFAULT 'WMS 每日回传'
);

CREATE TABLE IF NOT EXISTS gov_recon_daily (
    recon_date       TEXT PRIMARY KEY,
    erp_qty          REAL NOT NULL DEFAULT 0,
    wms_qty          REAL NOT NULL DEFAULT 0,
    diff_qty         REAL NOT NULL DEFAULT 0,
    diff_pct         REAL NOT NULL DEFAULT 0,
    sku_rows         INTEGER NOT NULL DEFAULT 0,
    quarantined_rows INTEGER NOT NULL DEFAULT 0,
    breaker_threshold REAL NOT NULL DEFAULT 0.5,
    status           TEXT NOT NULL DEFAULT '正常',
    frozen_orders    INTEGER NOT NULL DEFAULT 0,
    note             TEXT NOT NULL DEFAULT '',
    updated_at       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS gov_quarantine (
    item_id        TEXT PRIMARY KEY,
    detected_at    TEXT NOT NULL DEFAULT '',
    source_system  TEXT NOT NULL DEFAULT '',
    entity         TEXT NOT NULL DEFAULT '',
    issue          TEXT NOT NULL DEFAULT '',
    raw_value      TEXT NOT NULL DEFAULT '',
    expected_value TEXT NOT NULL DEFAULT '',
    affected_rows  INTEGER NOT NULL DEFAULT 1,
    status         TEXT NOT NULL DEFAULT '待处置',
    owner          TEXT NOT NULL DEFAULT '',
    note           TEXT NOT NULL DEFAULT '',
    resolved_at    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS gov_policies (
    policy_key   TEXT PRIMARY KEY,
    label        TEXT NOT NULL,
    category     TEXT NOT NULL DEFAULT '三速时钟',
    value_num    REAL NOT NULL DEFAULT 0,
    unit         TEXT NOT NULL DEFAULT '',
    min_num      REAL NOT NULL DEFAULT 0,
    max_num      REAL NOT NULL DEFAULT 100,
    description  TEXT NOT NULL DEFAULT '',
    updated_by   TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS gov_flags (
    flag_key     TEXT PRIMARY KEY,
    label        TEXT NOT NULL,
    is_enabled   INTEGER NOT NULL DEFAULT 0,
    description  TEXT NOT NULL DEFAULT '',
    updated_by   TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS gov_shadow_runs (
    run_date             TEXT PRIMARY KEY,
    accuracy_delta_pct   REAL NOT NULL DEFAULT 0,
    saved_changeover_hours REAL NOT NULL DEFAULT 0,
    is_readonly          INTEGER NOT NULL DEFAULT 1,
    sample_orders        INTEGER NOT NULL DEFAULT 0,
    note                 TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS gov_unit_conversions (
    record_id       TEXT PRIMARY KEY,
    rule_code       TEXT NOT NULL,
    from_unit       TEXT NOT NULL DEFAULT '',
    to_unit         TEXT NOT NULL DEFAULT '',
    factor          REAL NOT NULL DEFAULT 1,
    raw_value       TEXT NOT NULL DEFAULT '',
    converted_value TEXT NOT NULL DEFAULT '',
    expected_value  TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT '已生效',
    trace_id        TEXT NOT NULL DEFAULT '',
    etl_batch_id    TEXT NOT NULL DEFAULT '',
    solver_run_id   TEXT NOT NULL DEFAULT '',
    applied_at      TEXT NOT NULL DEFAULT '',
    replay_count    INTEGER NOT NULL DEFAULT 0,
    note            TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS gov_change_requests (
    cr_no            TEXT PRIMARY KEY,
    created_at       TEXT NOT NULL DEFAULT '',
    scenario         TEXT NOT NULL DEFAULT '',
    scope            TEXT NOT NULL DEFAULT '',
    kpi_preview_json TEXT NOT NULL DEFAULT '{}',
    status           TEXT NOT NULL DEFAULT '待审批',
    actor            TEXT NOT NULL DEFAULT '',
    note             TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_gov_recon_date ON gov_recon_daily(recon_date);
CREATE INDEX IF NOT EXISTS idx_gov_quarantine_status ON gov_quarantine(status, detected_at);
CREATE INDEX IF NOT EXISTS idx_gov_cr_created ON gov_change_requests(created_at);

-- ============================================================================
-- 17. WP-15 统一化业务与运行期扩展表（100% 声明化，消除运行期散落建表）
-- ============================================================================

CREATE TABLE IF NOT EXISTS system_seed_flags (
    flag_key   TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT '',
    done_at    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS alert_rules (
    id                       INTEGER PRIMARY KEY,
    load_warn_pct            REAL NOT NULL DEFAULT 95.0,
    inventory_min_days       REAL NOT NULL DEFAULT 7.0,
    forecast_drift_pct       REAL NOT NULL DEFAULT 15.0,
    notify_material_shortage INTEGER NOT NULL DEFAULT 1,
    notify_data_anomaly      INTEGER NOT NULL DEFAULT 1,
    updated_at               TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS notification_states (
    notif_key  TEXT PRIMARY KEY,
    status     TEXT NOT NULL DEFAULT 'unread',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS warehouses (
    warehouse_code    TEXT PRIMARY KEY,
    warehouse_name    TEXT NOT NULL,
    role              TEXT NOT NULL DEFAULT 'RDC',
    region            TEXT NOT NULL DEFAULT '',
    capacity_cases    REAL NOT NULL DEFAULT 10000,
    freight_per_truck REAL NOT NULL DEFAULT 10000,
    cases_per_truck   REAL NOT NULL DEFAULT 1500,
    is_active         INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS freight_matrix (
    from_warehouse_code TEXT NOT NULL,
    to_warehouse_code   TEXT NOT NULL,
    freight_per_truck   REAL NOT NULL DEFAULT 10500,
    cases_per_truck     REAL NOT NULL DEFAULT 1500,
    lead_time_days      INTEGER NOT NULL DEFAULT 2,
    unit_freight_yuan   REAL NOT NULL DEFAULT 7.0,
    PRIMARY KEY (from_warehouse_code, to_warehouse_code)
);

CREATE TABLE IF NOT EXISTS warehouse_sku_stock (
    warehouse_code        TEXT NOT NULL,
    sku_id                TEXT NOT NULL,
    on_hand               REAL NOT NULL DEFAULT 0,
    in_transit            REAL NOT NULL DEFAULT 0,
    safety_stock          REAL NOT NULL DEFAULT 0,
    avg_wk_demand         REAL NOT NULL DEFAULT 0,
    min_shelf_life_days   INTEGER NOT NULL DEFAULT 90,
    total_shelf_life_days INTEGER NOT NULL DEFAULT 180,
    PRIMARY KEY (warehouse_code, sku_id)
);
CREATE INDEX IF NOT EXISTS idx_wh_sku_stock_sku ON warehouse_sku_stock(sku_id);

CREATE TABLE IF NOT EXISTS processes (
    process_code TEXT PRIMARY KEY,
    process_name TEXT NOT NULL,
    category     TEXT NOT NULL,
    default_rate REAL NOT NULL DEFAULT 100.0,
    notes        TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS process_line_compat (
    process_code TEXT NOT NULL,
    line_code    TEXT NOT NULL,
    priority     INTEGER NOT NULL DEFAULT 1,
    eff_factor   REAL NOT NULL DEFAULT 1.0,
    is_enabled   INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (process_code, line_code)
);
CREATE INDEX IF NOT EXISTS idx_process_line_compat_line ON process_line_compat(line_code);

CREATE TABLE IF NOT EXISTS sku_line_rates (
    sku_id     TEXT NOT NULL,
    line_code  TEXT NOT NULL,
    net_rate   REAL NOT NULL DEFAULT 60.0,
    eff_factor REAL NOT NULL DEFAULT 1.0,
    is_primary INTEGER NOT NULL DEFAULT 0,
    is_enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (sku_id, line_code)
);
CREATE INDEX IF NOT EXISTS idx_sku_line_rates_line ON sku_line_rates(line_code);

CREATE TABLE IF NOT EXISTS line_daily_calendar (
    line_code          TEXT NOT NULL,
    plan_date          TEXT NOT NULL,
    shift_mode         TEXT NOT NULL DEFAULT 'standard',
    base_hours         REAL NOT NULL DEFAULT 8.0,
    overtime_hours     REAL NOT NULL DEFAULT 0.0,
    is_off             INTEGER NOT NULL DEFAULT 0,
    overtime_cost_rate REAL NOT NULL DEFAULT 1240.0,
    notes              TEXT NOT NULL DEFAULT '',
    updated_at         TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (line_code, plan_date)
);

CREATE TABLE IF NOT EXISTS shortage_allocations (
    sku_id        TEXT NOT NULL,
    channel_name  TEXT NOT NULL,
    priority_rank INTEGER NOT NULL DEFAULT 1,
    share_pct     REAL NOT NULL DEFAULT 25.0,
    updated_at    TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (sku_id, channel_name)
);

CREATE TABLE IF NOT EXISTS sku_consensus_overrides (
    version      TEXT NOT NULL,
    week_start   TEXT NOT NULL,
    sku_id       TEXT NOT NULL,
    override_qty REAL NOT NULL DEFAULT 0.0,
    note         TEXT NOT NULL DEFAULT '',
    updated_by   TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (version, week_start, sku_id)
);

CREATE TABLE IF NOT EXISTS planning_policies (
    id            INTEGER PRIMARY KEY,
    template_code TEXT NOT NULL DEFAULT 'fmcg_standard',
    policy_json   TEXT NOT NULL DEFAULT '{}',
    updated_by    TEXT NOT NULL DEFAULT '系统默认',
    updated_at    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sandbox_sessions (
    session_id          TEXT PRIMARY KEY,
    factory             TEXT NOT NULL DEFAULT 'all',
    actor               TEXT NOT NULL DEFAULT '计划员',
    ops_json            TEXT NOT NULL DEFAULT '[]',
    status              TEXT NOT NULL DEFAULT 'active',
    created_at          TEXT NOT NULL DEFAULT '',
    updated_at          TEXT NOT NULL DEFAULT '',
    expires_at          TEXT NOT NULL DEFAULT '',
    event_meta_json     TEXT NOT NULL DEFAULT '{}',
    candidates_json     TEXT NOT NULL DEFAULT '[]',
    active_candidate_id TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sandbox_saved_scenarios (
    scenario_id       TEXT PRIMARY KEY,
    name              TEXT NOT NULL,
    tier              TEXT NOT NULL DEFAULT 'saved',
    factory           TEXT NOT NULL DEFAULT 'all',
    actor             TEXT NOT NULL DEFAULT '计划员',
    source_session_id TEXT DEFAULT '',
    created_at        TEXT NOT NULL,
    basket_json       TEXT NOT NULL DEFAULT '[]',
    kpis_json         TEXT NOT NULL DEFAULT '{}',
    delta_json        TEXT NOT NULL DEFAULT '{}',
    note              TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS safety_stock_borrows (
    borrow_id          TEXT PRIMARY KEY,
    mo_id              TEXT NOT NULL,
    sku_id             TEXT NOT NULL,
    sku_name           TEXT NOT NULL DEFAULT '',
    line_code          TEXT NOT NULL DEFAULT '',
    plan_date          TEXT NOT NULL DEFAULT '',
    demand_qty         REAL NOT NULL DEFAULT 0.0,
    scheduled_prod_qty REAL NOT NULL DEFAULT 0.0,
    borrowed_ss_qty    REAL NOT NULL DEFAULT 0.0,
    remaining_ss_qty   REAL NOT NULL DEFAULT 0.0,
    remaining_dos_days REAL NOT NULL DEFAULT 0.0,
    replenish_date     TEXT NOT NULL DEFAULT '',
    replenish_mo_id    TEXT NOT NULL DEFAULT '',
    actor              TEXT NOT NULL DEFAULT '排程员',
    reason             TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT '已生效',
    created_at         TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS safety_stock_schedules (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id           TEXT NOT NULL,
    warehouse_code   TEXT NOT NULL,
    safety_stock_qty REAL NOT NULL,
    effective_from   TEXT NOT NULL,
    effective_to     TEXT NOT NULL,
    source           TEXT NOT NULL DEFAULT 'model',
    calc_json        TEXT NOT NULL DEFAULT '{}',
    expires_at       TEXT NOT NULL DEFAULT '',
    reason           TEXT NOT NULL DEFAULT '',
    actor            TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ss_sched_sku_wh ON safety_stock_schedules(sku_id, warehouse_code);

CREATE TABLE IF NOT EXISTS event_calendar (
    event_id        TEXT PRIMARY KEY,
    event_name      TEXT NOT NULL,
    event_type      TEXT NOT NULL DEFAULT 'holiday',
    start_date      TEXT NOT NULL,
    end_date        TEXT NOT NULL,
    uplift_pct      REAL NOT NULL DEFAULT 25.0,
    dip_pct         REAL NOT NULL DEFAULT 0.0,
    lead_weeks      INTEGER NOT NULL DEFAULT 4,
    tail_weeks      INTEGER NOT NULL DEFAULT 2,
    categories_json TEXT NOT NULL DEFAULT '["all"]',
    is_enabled      INTEGER NOT NULL DEFAULT 1,
    notes           TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS material_lots (
    lot_id         TEXT PRIMARY KEY,
    material_id    TEXT NOT NULL,
    batch_no       TEXT NOT NULL,
    warehouse_code TEXT NOT NULL DEFAULT 'DG-RM',
    mfg_date       TEXT NOT NULL,
    expire_date    TEXT NOT NULL,
    qty            REAL NOT NULL DEFAULT 0.0,
    qc_status      TEXT NOT NULL DEFAULT 'released',
    storage_type   TEXT NOT NULL DEFAULT 'ambient',
    updated_at     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_material_lots_mat_exp ON material_lots(material_id, expire_date ASC);

CREATE TABLE IF NOT EXISTS material_alternates (
    material_id       TEXT PRIMARY KEY,
    alt_material_id   TEXT NOT NULL,
    alt_material_name TEXT NOT NULL,
    supplier          TEXT NOT NULL DEFAULT '',
    available_qty     REAL NOT NULL DEFAULT 0,
    unit              TEXT NOT NULL DEFAULT 'kg',
    conversion_ratio  REAL NOT NULL DEFAULT 1.0,
    cost_delta_pct    REAL NOT NULL DEFAULT 0.0,
    is_enabled        INTEGER NOT NULL DEFAULT 0,
    approved_by       TEXT NOT NULL DEFAULT '品控部',
    updated_at        TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS material_safety_overrides (
    material_id        TEXT PRIMARY KEY,
    orig_safety_stock  REAL NOT NULL DEFAULT 0.0,
    relax_pct          REAL NOT NULL DEFAULT 0.0,
    expedited_eta_date TEXT NOT NULL DEFAULT '',
    reason             TEXT NOT NULL DEFAULT '',
    actor              TEXT NOT NULL DEFAULT '',
    updated_at         TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS alt_bom_rules (
    primary_material_id  TEXT PRIMARY KEY,
    alt_material_id      TEXT NOT NULL,
    alt_material_name    TEXT NOT NULL,
    unit_cost_delta_yuan REAL DEFAULT 0,
    lead_time_days       INTEGER DEFAULT 1,
    quality_note         TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS alt_bom_approvals (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    mo_id                 TEXT NOT NULL,
    sku_id                TEXT NOT NULL,
    sku_name              TEXT NOT NULL,
    primary_material_id   TEXT NOT NULL,
    primary_material_name TEXT NOT NULL,
    alt_material_id       TEXT NOT NULL,
    alt_material_name     TEXT NOT NULL,
    extra_cost_yuan       REAL DEFAULT 0,
    actor                 TEXT DEFAULT '计划员',
    applied_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inventory_lots (
    lot_id               TEXT PRIMARY KEY,
    sku_id               TEXT NOT NULL,
    warehouse_code       TEXT NOT NULL,
    lot_no               TEXT NOT NULL,
    mfg_date             TEXT NOT NULL,
    expire_date          TEXT NOT NULL,
    qty                  REAL NOT NULL DEFAULT 0,
    qc_status            TEXT NOT NULL DEFAULT 'released',
    release_available_at TEXT NOT NULL DEFAULT '',
    source_mo            TEXT NOT NULL DEFAULT '',
    updated_at           TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_inventory_lots_sku_wh ON inventory_lots(sku_id, warehouse_code);

CREATE TABLE IF NOT EXISTS channel_eligibility_rules (
    rule_id             TEXT PRIMARY KEY,
    channel_name        TEXT NOT NULL UNIQUE,
    min_remaining_ratio REAL NOT NULL DEFAULT 0.333,
    hold_hours_default  REAL NOT NULL DEFAULT 48.0,
    description         TEXT NOT NULL DEFAULT '',
    updated_at          TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS channel_shelf_life_rules (
    rule_id             TEXT PRIMARY KEY,
    channel_name        TEXT NOT NULL UNIQUE,
    min_remaining_ratio REAL NOT NULL DEFAULT 0.5,
    min_accept_pct      REAL NOT NULL DEFAULT 50.0,
    description         TEXT NOT NULL DEFAULT '',
    updated_at          TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS customer_shelf_life_rules (
    rule_id        TEXT PRIMARY KEY,
    customer_name  TEXT NOT NULL DEFAULT '',
    channel        TEXT NOT NULL DEFAULT '',
    min_accept_pct REAL NOT NULL DEFAULT 33.33,
    qa_hold_hours  REAL NOT NULL DEFAULT 0.0,
    priority       INTEGER NOT NULL DEFAULT 10,
    notes          TEXT NOT NULL DEFAULT '',
    updated_at     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS finished_goods_batches (
    batch_no              TEXT PRIMARY KEY,
    sku_id                TEXT NOT NULL,
    sku_name              TEXT NOT NULL,
    mo_id                 TEXT NOT NULL DEFAULT '',
    line_code             TEXT NOT NULL DEFAULT '',
    warehouse_code        TEXT NOT NULL DEFAULT 'WH-DG',
    production_date       TEXT NOT NULL,
    expiry_date           TEXT NOT NULL,
    total_shelf_life_days INTEGER NOT NULL DEFAULT 180,
    qty                   REAL NOT NULL DEFAULT 0.0,
    remaining_qty         REAL NOT NULL DEFAULT 0.0,
    status                TEXT NOT NULL DEFAULT '待检',
    qa_release_at         TEXT NOT NULL DEFAULT '',
    qa_checked_at         TEXT NOT NULL DEFAULT '',
    created_at            TEXT NOT NULL DEFAULT '',
    updated_at            TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS atp_soft_pegs (
    peg_id             TEXT PRIMARY KEY,
    sku_id             TEXT NOT NULL,
    sku_name           TEXT NOT NULL DEFAULT '',
    customer           TEXT NOT NULL DEFAULT '',
    channel            TEXT NOT NULL DEFAULT '',
    warehouse_code     TEXT NOT NULL DEFAULT '',
    qty                REAL NOT NULL,
    requested_due_date TEXT NOT NULL DEFAULT '',
    promised_date      TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT 'reserved',
    expires_at         TEXT NOT NULL,
    created_by         TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL,
    note               TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_atp_soft_pegs_sku_status ON atp_soft_pegs(sku_id, status);

CREATE TABLE IF NOT EXISTS plan_versions (
    version_id            TEXT PRIMARY KEY,
    domain                TEXT NOT NULL,
    version_tag           TEXT NOT NULL,
    status                TEXT NOT NULL DEFAULT 'published',
    is_active             INTEGER NOT NULL DEFAULT 0,
    created_by            TEXT NOT NULL DEFAULT '计划主管',
    created_at            TEXT NOT NULL,
    notes                 TEXT NOT NULL DEFAULT '',
    kpi_summary_json      TEXT NOT NULL DEFAULT '{}',
    snapshot_payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_plan_versions_domain_active ON plan_versions(domain, is_active);

CREATE TABLE IF NOT EXISTS sop_consensus (
    version            TEXT NOT NULL,
    week_start         TEXT NOT NULL,
    sku_id             TEXT NOT NULL DEFAULT 'ALL',
    baseline_qty       REAL NOT NULL DEFAULT 0,
    seasonal_qty       REAL NOT NULL DEFAULT 0,
    activity_qty       REAL NOT NULL DEFAULT 0,
    pullforward_qty    REAL NOT NULL DEFAULT 0,
    sales_target_qty   REAL NOT NULL DEFAULT 0,
    consensus_qty      REAL NOT NULL DEFAULT 0,
    manual_adj_qty     REAL NOT NULL DEFAULT 0,
    prev_consensus_qty REAL NOT NULL DEFAULT 0,
    updated_by         TEXT NOT NULL DEFAULT '',
    updated_at         TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (version, week_start, sku_id)
);

CREATE TABLE IF NOT EXISTS sop_consensus_split (
    version    TEXT NOT NULL,
    week_start TEXT NOT NULL,
    parent_sku TEXT NOT NULL,
    child_key  TEXT NOT NULL,
    weight     REAL NOT NULL DEFAULT 0,
    qty        REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (version, week_start, child_key)
);

CREATE TABLE IF NOT EXISTS sku_warehouse_split (
    sku_id         TEXT NOT NULL,
    warehouse_code TEXT NOT NULL,
    warehouse_name TEXT NOT NULL,
    share          REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (sku_id, warehouse_code)
);

CREATE TABLE IF NOT EXISTS sop_publish_log (
    receipt_no   TEXT PRIMARY KEY,
    version      TEXT NOT NULL,
    weeks        TEXT NOT NULL,
    total_qty    REAL NOT NULL DEFAULT 0,
    actor        TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS consensus_edit_log (
    log_id      TEXT PRIMARY KEY,
    version     TEXT NOT NULL DEFAULT '',
    week_start  TEXT NOT NULL DEFAULT '',
    sku_id      TEXT NOT NULL DEFAULT 'ALL',
    before_mode TEXT NOT NULL DEFAULT 'auto',
    before_qty  REAL,
    auto_qty    REAL NOT NULL DEFAULT 0.0,
    after_qty   REAL NOT NULL DEFAULT 0.0,
    reason_code TEXT NOT NULL DEFAULT '',
    reason_text TEXT NOT NULL DEFAULT '',
    actor       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT '',
    reverted    INTEGER NOT NULL DEFAULT 0,
    reverted_at TEXT NOT NULL DEFAULT '',
    revert_of   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS pending_work_orders (
    pool_id            TEXT PRIMARY KEY,
    sku_id             TEXT NOT NULL,
    sku_name           TEXT NOT NULL,
    line_code          TEXT NOT NULL,
    factory_code       TEXT NOT NULL,
    source_week        TEXT NOT NULL,
    gross_qty          REAL NOT NULL,
    available_inv      REAL NOT NULL,
    safety_stock_qty   REAL NOT NULL,
    net_qty            REAL NOT NULL,
    customer_due_date  TEXT NOT NULL,
    latest_finish_date TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT '待排产',
    created_by         TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_pending_wo_sku_status ON pending_work_orders(sku_id, status);

CREATE TABLE IF NOT EXISTS drp_approvals (
    proposal_id   TEXT PRIMARY KEY,
    proposal_kind TEXT NOT NULL DEFAULT '',
    route_id      TEXT NOT NULL DEFAULT '',
    sku_id        TEXT NOT NULL DEFAULT '',
    qty           REAL NOT NULL DEFAULT 0.0,
    payload_json  TEXT NOT NULL DEFAULT '{}',
    result_json   TEXT NOT NULL DEFAULT '{}',
    actor         TEXT NOT NULL DEFAULT '',
    approved_at   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS drp_transit_orders (
    transit_id          TEXT PRIMARY KEY,
    proposal_id         TEXT NOT NULL DEFAULT '',
    route_id            TEXT NOT NULL DEFAULT '',
    sku_id              TEXT NOT NULL,
    sku_name            TEXT NOT NULL DEFAULT '',
    from_warehouse_code TEXT NOT NULL,
    to_warehouse_code   TEXT NOT NULL,
    qty                 REAL NOT NULL DEFAULT 0,
    transit_days        INTEGER NOT NULL DEFAULT 2,
    ship_date           TEXT NOT NULL DEFAULT '',
    eta_date            TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL DEFAULT 'in_transit',
    freight_yuan        REAL NOT NULL DEFAULT 0,
    actor               TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL DEFAULT '',
    received_at         TEXT NOT NULL DEFAULT '',
    received_by         TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sku_inventory_params (
    sku_id              TEXT PRIMARY KEY,
    reorder_mode        TEXT NOT NULL DEFAULT 'min_max',
    moq_qty             REAL NOT NULL DEFAULT 100.0,
    max_stock_days      REAL NOT NULL DEFAULT 35.0,
    transfer_floor_days REAL NOT NULL DEFAULT 14.0,
    updated_by          TEXT NOT NULL DEFAULT '',
    updated_at          TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sku_analog_map (
    sku_id        TEXT PRIMARY KEY,
    analog_sku_id TEXT NOT NULL DEFAULT '',
    scale_factor  REAL NOT NULL DEFAULT 1.0,
    updated_at    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sku_unit_conversions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id         TEXT NOT NULL,
    unit_name      TEXT NOT NULL,
    factor_to_base REAL NOT NULL DEFAULT 1.0,
    is_base        INTEGER NOT NULL DEFAULT 0,
    notes          TEXT NOT NULL DEFAULT '',
    updated_at     TEXT NOT NULL DEFAULT '',
    UNIQUE(sku_id, unit_name)
);

CREATE TABLE IF NOT EXISTS cockpit_alert_resolutions (
    alert_id      TEXT PRIMARY KEY,
    playbook_type TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL DEFAULT '',
    actor         TEXT NOT NULL DEFAULT '',
    resolved_at   TEXT NOT NULL DEFAULT '',
    before_json   TEXT NOT NULL DEFAULT '{}',
    after_json    TEXT NOT NULL DEFAULT '{}',
    receipt_text  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS industry_intel_batches (
    batch_id      TEXT PRIMARY KEY,
    fetched_at    TEXT NOT NULL DEFAULT '',
    expires_at    TEXT NOT NULL DEFAULT '',
    source_status TEXT NOT NULL DEFAULT 'live',
    source_note   TEXT NOT NULL DEFAULT '',
    item_count    INTEGER DEFAULT 0,
    red_count     INTEGER DEFAULT 0,
    orange_count  INTEGER DEFAULT 0,
    pack_id       TEXT NOT NULL DEFAULT 'fmcg_food'
);

CREATE TABLE IF NOT EXISTS industry_intel_items (
    item_id             TEXT PRIMARY KEY,
    title               TEXT NOT NULL,
    summary             TEXT NOT NULL DEFAULT '',
    source_name         TEXT NOT NULL DEFAULT '',
    source_url          TEXT NOT NULL DEFAULT '',
    published_at        TEXT NOT NULL DEFAULT '',
    fetched_at          TEXT NOT NULL DEFAULT '',
    category            TEXT NOT NULL DEFAULT '',
    risk_level          TEXT NOT NULL DEFAULT 'yellow',
    risk_label          TEXT NOT NULL DEFAULT '一般关注',
    relevance_score     REAL DEFAULT 0.0,
    quant_impact_json   TEXT NOT NULL DEFAULT '{}',
    sandbox_preset_json TEXT NOT NULL DEFAULT '{}',
    tags_json           TEXT NOT NULL DEFAULT '[]',
    dedupe_key          TEXT NOT NULL DEFAULT '',
    is_fallback         INTEGER NOT NULL DEFAULT 0,
    batch_id            TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_intel_items_batch_risk ON industry_intel_items(batch_id, risk_level);

CREATE TABLE IF NOT EXISTS weather_cache (
    cache_key     TEXT PRIMARY KEY,
    location_name TEXT NOT NULL DEFAULT '',
    latitude      REAL,
    longitude     REAL,
    timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    start_date    TEXT NOT NULL DEFAULT '',
    end_date      TEXT NOT NULL DEFAULT '',
    data_kind     TEXT NOT NULL DEFAULT '',
    source_status TEXT NOT NULL DEFAULT 'live',
    payload_json  TEXT NOT NULL DEFAULT '{}',
    fetched_at    TEXT NOT NULL DEFAULT '',
    expires_at    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS weather_demand_adjustments (
    version       TEXT NOT NULL DEFAULT '',
    sku_id        TEXT NOT NULL DEFAULT '',
    week_start    TEXT NOT NULL DEFAULT '',
    factory_code  TEXT NOT NULL DEFAULT '',
    location      TEXT NOT NULL DEFAULT '',
    week_avg_temp REAL,
    week_max_temp REAL,
    week_min_temp REAL,
    precip_mm     REAL,
    rain_days     INTEGER DEFAULT 0,
    category      TEXT NOT NULL DEFAULT '',
    uplift_pct    REAL DEFAULT 0.0,
    delta_qty     REAL DEFAULT 0.0,
    rule_note     TEXT NOT NULL DEFAULT '',
    data_kind     TEXT NOT NULL DEFAULT '',
    source_status TEXT NOT NULL DEFAULT '',
    computed_at   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (version, sku_id, week_start)
);

CREATE TABLE IF NOT EXISTS sales_shipments (
    shipment_id    TEXT PRIMARY KEY,
    order_id       TEXT NOT NULL DEFAULT '',
    customer       TEXT NOT NULL DEFAULT '',
    channel        TEXT NOT NULL DEFAULT '',
    sku_id         TEXT NOT NULL,
    sku_name       TEXT NOT NULL DEFAULT '',
    batch_no       TEXT NOT NULL DEFAULT '',
    qty            REAL NOT NULL DEFAULT 0.0,
    warehouse_code TEXT NOT NULL DEFAULT '',
    ship_date      TEXT NOT NULL DEFAULT '',
    actor          TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mes_production_reports (
    report_id    TEXT PRIMARY KEY,
    mo_id        TEXT NOT NULL,
    report_date  TEXT NOT NULL DEFAULT '',
    good_qty     REAL NOT NULL DEFAULT 0.0,
    scrap_qty    REAL NOT NULL DEFAULT 0.0,
    actual_hours REAL NOT NULL DEFAULT 0.0,
    operator     TEXT NOT NULL DEFAULT '',
    notes        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS stock_ledger (
    ledger_id      TEXT PRIMARY KEY,
    move_type      TEXT NOT NULL DEFAULT '',
    ref_id         TEXT NOT NULL DEFAULT '',
    sku_id         TEXT NOT NULL DEFAULT '',
    material_id    TEXT NOT NULL DEFAULT '',
    batch_no       TEXT NOT NULL DEFAULT '',
    warehouse_code TEXT NOT NULL DEFAULT '',
    qty            REAL NOT NULL DEFAULT 0.0,
    occurred_at    TEXT NOT NULL DEFAULT '',
    notes          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_stock_ledger_sku_time ON stock_ledger(sku_id, occurred_at);

CREATE TABLE IF NOT EXISTS ingestion_rollback_snapshots (
    job_id         TEXT PRIMARY KEY,
    target_table   TEXT NOT NULL,
    row_count      INTEGER NOT NULL DEFAULT 0,
    snapshot_json  TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    rolled_back_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS shadow_run_snapshots (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_code         TEXT NOT NULL,
    actor                 TEXT NOT NULL,
    note                  TEXT NOT NULL DEFAULT '',
    excel_otd_pct         REAL NOT NULL,
    aps_otd_pct           REAL NOT NULL,
    otd_gain_pct          REAL NOT NULL,
    excel_changeover_h    REAL NOT NULL,
    aps_changeover_h      REAL NOT NULL,
    changeover_saved_h    REAL NOT NULL,
    excel_risk_sales_yuan REAL NOT NULL,
    aps_risk_sales_yuan   REAL NOT NULL,
    protected_sales_yuan  REAL NOT NULL,
    annualized_roi_yuan   REAL NOT NULL,
    created_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trace_feedback (
    trace_id   TEXT PRIMARY KEY,
    rating     TEXT NOT NULL DEFAULT '',
    comment    TEXT NOT NULL DEFAULT '',
    actor      TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS aps_wo_interventions (
    mo_id             TEXT PRIMARY KEY,
    check_status      TEXT NOT NULL DEFAULT '',
    override_reason   TEXT NOT NULL DEFAULT '',
    replenish_warning TEXT NOT NULL DEFAULT '',
    overtime_hours    REAL NOT NULL DEFAULT 0,
    expedite_note     TEXT NOT NULL DEFAULT '',
    updated_by        TEXT NOT NULL DEFAULT '',
    updated_at        TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS aps_load_profile_state (
    id                         INTEGER PRIMARY KEY CHECK (id = 1),
    mode                       TEXT NOT NULL DEFAULT 'normal',
    activated_at               TEXT DEFAULT '',
    actor                      TEXT DEFAULT '',
    baseline_snapshot_json     TEXT DEFAULT '{}',
    inserted_mo_ids_json       TEXT DEFAULT '[]',
    inserted_downtime_ids_json TEXT DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS aps_stability_locks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    factory_code TEXT NOT NULL DEFAULT 'all',
    line_code    TEXT NOT NULL DEFAULT 'all',
    locked_until TEXT NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    actor        TEXT NOT NULL DEFAULT '计划员',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bom_stage_precedence (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    fg_sku_id     TEXT NOT NULL,
    semi_sku_id   TEXT NOT NULL,
    min_lag_hours REAL NOT NULL DEFAULT 2.0,
    max_lag_hours REAL NOT NULL DEFAULT 24.0,
    stage_note    TEXT NOT NULL DEFAULT '',
    UNIQUE(fg_sku_id, semi_sku_id)
);

CREATE TABLE IF NOT EXISTS equipment_mttr_history (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    line_code            TEXT NOT NULL,
    fault_category       TEXT NOT NULL,
    fault_code           TEXT NOT NULL DEFAULT '',
    fault_desc           TEXT NOT NULL DEFAULT '',
    mwt_hours            REAL NOT NULL DEFAULT 0.5,
    repair_hours         REAL NOT NULL DEFAULT 2.5,
    total_downtime_hours REAL NOT NULL DEFAULT 3.0,
    spare_part_used      TEXT NOT NULL DEFAULT '',
    spare_in_stock       INTEGER NOT NULL DEFAULT 1,
    occurred_at          TEXT NOT NULL DEFAULT '',
    resolved_at          TEXT NOT NULL DEFAULT '',
    actor                TEXT NOT NULL DEFAULT '维修班组'
);

CREATE TABLE IF NOT EXISTS equipment_spare_parts (
    part_id         TEXT PRIMARY KEY,
    part_name       TEXT NOT NULL,
    line_code       TEXT NOT NULL,
    fault_category  TEXT NOT NULL,
    on_hand_qty     INTEGER NOT NULL DEFAULT 2,
    lead_time_hours REAL NOT NULL DEFAULT 16.0
);

CREATE TABLE IF NOT EXISTS secondary_resources (
    res_id          TEXT PRIMARY KEY,
    res_name        TEXT NOT NULL,
    res_type        TEXT NOT NULL,
    total_units     INTEGER NOT NULL DEFAULT 1,
    factory_code    TEXT NOT NULL DEFAULT 'DG',
    line_codes_json TEXT NOT NULL DEFAULT '[]',
    notes           TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sku_secondary_requirements (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id         TEXT NOT NULL,
    res_id         TEXT NOT NULL,
    units_required INTEGER NOT NULL DEFAULT 1,
    phase          TEXT NOT NULL DEFAULT 'all',
    UNIQUE(sku_id, res_id)
);

CREATE TABLE IF NOT EXISTS storage_buffers (
    buffer_id          TEXT PRIMARY KEY,
    buffer_name        TEXT NOT NULL,
    factory_code       TEXT NOT NULL DEFAULT 'DG',
    categories_json    TEXT NOT NULL DEFAULT '[]',
    max_capacity_cases REAL NOT NULL DEFAULT 10000.0,
    current_used_cases REAL NOT NULL DEFAULT 4200.0,
    max_hold_hours     REAL NOT NULL DEFAULT 72.0
);

CREATE TABLE IF NOT EXISTS qms_quality_holds (
    hold_id        TEXT PRIMARY KEY,
    batch_no       TEXT NOT NULL,
    item_code      TEXT NOT NULL,
    item_type      TEXT NOT NULL DEFAULT 'material',
    item_name      TEXT NOT NULL,
    quarantine_qty REAL NOT NULL DEFAULT 0.0,
    unit           TEXT NOT NULL DEFAULT 'kg',
    reason         TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'QUARANTINED',
    mo_id          TEXT DEFAULT '',
    created_by     TEXT DEFAULT 'QMS质检员',
    created_at     TEXT NOT NULL,
    resolved_at    TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS scrap_replenish_orders (
    replenish_id    TEXT PRIMARY KEY,
    source_mo_id    TEXT NOT NULL,
    sku_id          TEXT NOT NULL,
    sku_name        TEXT NOT NULL,
    line_code       TEXT NOT NULL,
    scrap_qty       REAL NOT NULL DEFAULT 0.0,
    replenish_qty   REAL NOT NULL DEFAULT 0.0,
    replenish_mo_id TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT '已自动生成补单',
    reason          TEXT DEFAULT '',
    created_by      TEXT DEFAULT '车间质检',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subcontractor_calendars (
    vendor_code          TEXT PRIMARY KEY,
    vendor_name          TEXT NOT NULL,
    capability_tags      TEXT NOT NULL DEFAULT '',
    daily_capacity_cases REAL NOT NULL DEFAULT 1500.0,
    truck_cutoff_hour    INTEGER NOT NULL DEFAULT 16,
    transit_lead_days    INTEGER NOT NULL DEFAULT 1,
    workdays_mask        TEXT NOT NULL DEFAULT '1,2,3,4,5,6',
    unit_cost_yuan       REAL NOT NULL DEFAULT 4.5,
    status               TEXT NOT NULL DEFAULT '可用'
);

CREATE TABLE IF NOT EXISTS subcontract_orders (
    sub_mo_id               TEXT PRIMARY KEY,
    source_mo_id            TEXT DEFAULT '',
    vendor_code             TEXT NOT NULL,
    sku_id                  TEXT NOT NULL,
    sku_name                TEXT NOT NULL,
    qty                     REAL NOT NULL DEFAULT 0.0,
    dispatch_date           TEXT NOT NULL,
    effective_dispatch_date TEXT NOT NULL,
    dispatch_hour           INTEGER NOT NULL DEFAULT 14,
    cutoff_met              INTEGER NOT NULL DEFAULT 1,
    expected_return_date    TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT '已下发委外',
    notes                   TEXT DEFAULT '',
    created_by              TEXT DEFAULT '计划员',
    created_at              TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS autonomy_green_digest (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    digest_date TEXT NOT NULL,
    zone        TEXT NOT NULL DEFAULT 'green',
    action_type TEXT NOT NULL,
    sku_id      TEXT NOT NULL DEFAULT '',
    mo_id       TEXT NOT NULL DEFAULT '',
    line_code   TEXT NOT NULL DEFAULT '',
    qty_delta   REAL NOT NULL DEFAULT 0,
    summary     TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS planning_feature_registry (
    feature_key TEXT PRIMARY KEY,
    enabled     INTEGER NOT NULL DEFAULT 1,
    mode        TEXT NOT NULL DEFAULT 'soft',
    params_json TEXT NOT NULL DEFAULT '{}',
    updated_by  TEXT NOT NULL DEFAULT '系统预置',
    updated_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS seed_state (
    key        TEXT PRIMARY KEY,
    version    TEXT NOT NULL DEFAULT '',
    applied_at TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mrp_purchase_orders (
    po_id              TEXT PRIMARY KEY,
    material_id        TEXT NOT NULL,
    material_name      TEXT NOT NULL DEFAULT '',
    supplier           TEXT NOT NULL DEFAULT '',
    order_qty          REAL NOT NULL DEFAULT 0.0,
    unit               TEXT NOT NULL DEFAULT 'kg',
    unit_cost          REAL NOT NULL DEFAULT 0.0,
    est_amount         REAL NOT NULL DEFAULT 0.0,
    need_by_date       TEXT NOT NULL DEFAULT '',
    order_release_date TEXT NOT NULL DEFAULT '',
    eta_date           TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT '已下达',
    impacted_mos       TEXT NOT NULL DEFAULT '',
    actor              TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL DEFAULT '',
    updated_at         TEXT NOT NULL DEFAULT ''
);

-- Wave 2A (Batch 2): 后半段闭环（客户/多行销售订单/真实销售申报/供应商/采购PO与收货/车间安灯）
CREATE TABLE IF NOT EXISTS customers (
    customer_code TEXT PRIMARY KEY,
    customer_name TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '商超',
    tier TEXT NOT NULL DEFAULT 'KA',
    credit_limit_yuan REAL NOT NULL DEFAULT 0,
    payment_terms_days INTEGER NOT NULL DEFAULT 30,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sales_order_headers (
    header_id TEXT PRIMARY KEY,
    customer_code TEXT NOT NULL DEFAULT '',
    customer_name TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '商超',
    order_date TEXT NOT NULL DEFAULT '',
    due_date TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT '高',
    status TEXT NOT NULL DEFAULT '已确认',
    notes TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sales_declarations (
    decl_id TEXT PRIMARY KEY,
    sku_id TEXT NOT NULL,
    week_start TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '全渠道',
    declared_qty REAL NOT NULL DEFAULT 0,
    actor TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS suppliers (
    supplier_code TEXT PRIMARY KEY,
    supplier_name TEXT NOT NULL,
    material_id TEXT NOT NULL DEFAULT '',
    lead_time_days INTEGER NOT NULL DEFAULT 7,
    moq REAL NOT NULL DEFAULT 100,
    unit_price REAL NOT NULL DEFAULT 0,
    weekly_capacity REAL NOT NULL DEFAULT 0,
    contact TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS purchase_orders (
    po_id TEXT PRIMARY KEY,
    supplier_code TEXT NOT NULL DEFAULT '',
    supplier_name TEXT NOT NULL,
    material_id TEXT NOT NULL,
    material_name TEXT NOT NULL,
    ordered_qty REAL NOT NULL DEFAULT 0,
    received_qty REAL NOT NULL DEFAULT 0,
    qc_passed_qty REAL NOT NULL DEFAULT 0,
    unit_cost REAL NOT NULL DEFAULT 0,
    unit TEXT NOT NULL DEFAULT 'kg',
    eta_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '已下发',
    actor TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS purchase_receipts (
    receipt_id TEXT PRIMARY KEY,
    po_id TEXT NOT NULL,
    material_id TEXT NOT NULL,
    received_qty REAL NOT NULL DEFAULT 0,
    qc_status TEXT NOT NULL DEFAULT '合格入库',
    warehouse_code TEXT NOT NULL DEFAULT 'WH-DG',
    actor TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS shopfloor_andon_reports (
    andon_id TEXT PRIMARY KEY,
    line_code TEXT NOT NULL,
    mo_id TEXT NOT NULL DEFAULT '',
    incident_type TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT '中',
    description TEXT NOT NULL DEFAULT '',
    photo_data_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '待处理',
    reporter TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

-- Wave 2B (Batch 2): 角色协同/个人待办SLA/评论@留痕/计划变更通知回执/按人通知状态
CREATE TABLE IF NOT EXISTS user_notification_states (
    user_id TEXT NOT NULL,
    notif_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unread',
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, notif_key)
);

CREATE TABLE IF NOT EXISTS collaboration_todos (
    todo_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '异常处置',
    target_type TEXT NOT NULL DEFAULT 'exception',
    target_id TEXT NOT NULL DEFAULT '',
    target_route TEXT NOT NULL DEFAULT '/decisions',
    assignee_username TEXT NOT NULL DEFAULT '',
    assignee_name TEXT NOT NULL DEFAULT '',
    assignee_role TEXT NOT NULL DEFAULT '',
    creator TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT '中',
    due_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '待处理',
    resolution_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS object_comments (
    comment_id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    author_username TEXT NOT NULL DEFAULT '',
    author_name TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    mentions_json TEXT NOT NULL DEFAULT '[]',
    attachment_name TEXT NOT NULL DEFAULT '',
    attachment_note TEXT NOT NULL DEFAULT '',
    is_pinned_decision INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS plan_change_notices (
    notice_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL DEFAULT '排程变更',
    target_obj TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    target_roles_json TEXT NOT NULL DEFAULT '[]',
    target_users_json TEXT NOT NULL DEFAULT '[]',
    ack_users_json TEXT NOT NULL DEFAULT '[]',
    route TEXT NOT NULL DEFAULT '/aps',
    creator TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

-- Wave 2C (Batch 2): 周期复盘 KPI 历史快照与老板汇报限期只读分享链接
CREATE TABLE IF NOT EXISTS kpi_snapshots_history (
    snapshot_key TEXT PRIMARY KEY,
    period_type TEXT NOT NULL DEFAULT 'week',
    period_label TEXT NOT NULL,
    factory_code TEXT NOT NULL DEFAULT 'all',
    otd_pct REAL,
    kitting_rate_pct REAL,
    forecast_wape_pct REAL,
    forecast_bias_pct REAL,
    plan_attainment_pct REAL,
    inventory_dos_days REAL,
    target_otd_pct REAL NOT NULL DEFAULT 95.0,
    target_kitting_pct REAL NOT NULL DEFAULT 90.0,
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS executive_share_links (
    token TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    factory_code TEXT NOT NULL DEFAULT 'all',
    payload_json TEXT NOT NULL DEFAULT '{}',
    expires_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);


-- Wave 4A (M1/M2/M5/M6/M7/M13/M14): 核心制造建模表
CREATE TABLE IF NOT EXISTS sku_repack_transfers (
    transfer_id TEXT PRIMARY KEY,
    family_id TEXT NOT NULL,
    from_sku_id TEXT NOT NULL,
    to_sku_id TEXT NOT NULL,
    qty REAL NOT NULL DEFAULT 0.0,
    repack_loss_pct REAL NOT NULL DEFAULT 0.0,
    received_qty REAL NOT NULL DEFAULT 0.0,
    reason TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sfg_inventory (
    semi_sku_id TEXT PRIMARY KEY,
    semi_sku_name TEXT NOT NULL DEFAULT '',
    upstream_line_code TEXT NOT NULL DEFAULT '',
    factory_code TEXT NOT NULL DEFAULT 'DG',
    on_hand_qty REAL NOT NULL DEFAULT 0.0,
    reserved_qty REAL NOT NULL DEFAULT 0.0,
    safety_stock_qty REAL NOT NULL DEFAULT 0.0,
    unit TEXT NOT NULL DEFAULT 'kg',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS near_expiry_disposal_orders (
    disposal_id TEXT PRIMARY KEY,
    batch_no TEXT NOT NULL,
    sku_id TEXT NOT NULL,
    sku_name TEXT NOT NULL DEFAULT '',
    qty REAL NOT NULL DEFAULT 0.0,
    remaining_days INTEGER NOT NULL DEFAULT 0,
    remaining_ratio_pct REAL NOT NULL DEFAULT 0.0,
    pool_type TEXT NOT NULL DEFAULT '折扣特卖池',
    discount_pct REAL NOT NULL DEFAULT 30.0,
    recovered_yuan REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT '已落账',
    notes TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sales_order_deliveries (
    delivery_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    header_id TEXT NOT NULL DEFAULT '',
    batch_seq INTEGER NOT NULL DEFAULT 1,
    planned_date TEXT NOT NULL DEFAULT '',
    planned_qty REAL NOT NULL DEFAULT 0.0,
    shipped_qty REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT '待发运',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS batch_genealogy (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fg_batch_no TEXT NOT NULL,
    fg_sku_id TEXT NOT NULL,
    mo_id TEXT NOT NULL DEFAULT '',
    material_id TEXT NOT NULL,
    material_name TEXT NOT NULL DEFAULT '',
    material_lot_no TEXT NOT NULL,
    consumed_qty REAL NOT NULL DEFAULT 0.0,
    unit TEXT NOT NULL DEFAULT 'kg',
    recorded_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS customer_batch_locks (
    lock_id TEXT PRIMARY KEY,
    customer_code TEXT NOT NULL DEFAULT '',
    customer_name TEXT NOT NULL,
    order_id TEXT NOT NULL DEFAULT '',
    sku_id TEXT NOT NULL,
    batch_no TEXT NOT NULL,
    locked_qty REAL NOT NULL DEFAULT 0.0,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '已锁定',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS bom_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id TEXT NOT NULL,
    sku_name TEXT NOT NULL DEFAULT '',
    bom_version TEXT NOT NULL DEFAULT 'V1.0',
    effective_from TEXT NOT NULL DEFAULT '2026-01-01',
    effective_to TEXT NOT NULL DEFAULT '2099-12-31',
    material_id TEXT NOT NULL,
    material_name TEXT NOT NULL DEFAULT '',
    usage_per_unit REAL NOT NULL DEFAULT 0.0,
    unit TEXT NOT NULL DEFAULT 'kg',
    scrap_rate REAL NOT NULL DEFAULT 0.0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

-- Wave 4B (M3/M4/M8/M9/M10/M11/M15/M16/M17) 供应链与行业通用化建模表
CREATE TABLE IF NOT EXISTS dealer_channel_inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dealer_code TEXT NOT NULL,
    dealer_name TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT '经销商',
    sku_id TEXT NOT NULL,
    sku_name TEXT NOT NULL DEFAULT '',
    channel_on_hand_qty REAL NOT NULL DEFAULT 0.0,
    sell_in_30d_qty REAL NOT NULL DEFAULT 0.0,
    sell_out_30d_qty REAL NOT NULL DEFAULT 0.0,
    channel_dos_days REAL NOT NULL DEFAULT 0.0,
    stuffing_alert_level TEXT NOT NULL DEFAULT '正常',
    suggested_replenish_factor REAL NOT NULL DEFAULT 1.0,
    updated_at TEXT NOT NULL DEFAULT '',
    UNIQUE(dealer_code, sku_id)
);

CREATE TABLE IF NOT EXISTS promo_lifecycle_campaigns (
    campaign_id TEXT PRIMARY KEY,
    campaign_name TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '全渠道',
    sku_id TEXT NOT NULL,
    sku_name TEXT NOT NULL DEFAULT '',
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    discount_pct REAL NOT NULL DEFAULT 15.0,
    price_elasticity REAL NOT NULL DEFAULT 1.8,
    baseline_qty REAL NOT NULL DEFAULT 0.0,
    incremental_uplift_qty REAL NOT NULL DEFAULT 0.0,
    prebuild_weeks INTEGER NOT NULL DEFAULT 2,
    post_promo_dip_pct REAL NOT NULL DEFAULT 20.0,
    gift_sku_id TEXT NOT NULL DEFAULT '',
    gift_sku_name TEXT NOT NULL DEFAULT '',
    gift_ratio REAL NOT NULL DEFAULT 0.0,
    gift_planned_qty REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT '已生效',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS tooling_molds (
    mold_id TEXT PRIMARY KEY,
    mold_name TEXT NOT NULL,
    line_code TEXT NOT NULL DEFAULT '',
    compatible_family_id TEXT NOT NULL DEFAULT '',
    current_shots INTEGER NOT NULL DEFAULT 0,
    max_shots INTEGER NOT NULL DEFAULT 100000,
    changeover_min REAL NOT NULL DEFAULT 35.0,
    maintenance_window_start TEXT NOT NULL DEFAULT '',
    maintenance_window_end TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '在用',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS labor_skill_matrix (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    line_code TEXT NOT NULL,
    line_name TEXT NOT NULL DEFAULT '',
    factory_code TEXT NOT NULL DEFAULT '',
    skill_code TEXT NOT NULL,
    skill_name TEXT NOT NULL DEFAULT '',
    required_per_shift INTEGER NOT NULL DEFAULT 2,
    certified_headcount INTEGER NOT NULL DEFAULT 2,
    shift_pattern TEXT NOT NULL DEFAULT '两班倒',
    is_critical INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    UNIQUE(line_code, skill_code)
);

CREATE TABLE IF NOT EXISTS utility_constraints (
    utility_id TEXT PRIMARY KEY,
    factory_code TEXT NOT NULL DEFAULT '',
    utility_type TEXT NOT NULL DEFAULT '电力',
    utility_name TEXT NOT NULL,
    max_concurrent_capacity REAL NOT NULL DEFAULT 100.0,
    unit TEXT NOT NULL DEFAULT 'kW',
    peak_tariff_yuan REAL NOT NULL DEFAULT 1.18,
    flat_tariff_yuan REAL NOT NULL DEFAULT 0.72,
    valley_tariff_yuan REAL NOT NULL DEFAULT 0.34,
    peak_hours_desc TEXT NOT NULL DEFAULT '10:00-12:00, 14:00-19:00',
    valley_hours_desc TEXT NOT NULL DEFAULT '00:00-08:00',
    current_peak_load REAL NOT NULL DEFAULT 0.0,
    bound_lines TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS supplier_sourcing_tiers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    material_id TEXT NOT NULL,
    material_name TEXT NOT NULL DEFAULT '',
    supplier_code TEXT NOT NULL,
    supplier_name TEXT NOT NULL,
    tier_role TEXT NOT NULL DEFAULT '主供',
    quota_split_pct REAL NOT NULL DEFAULT 70.0,
    moq_qty REAL NOT NULL DEFAULT 500.0,
    unit TEXT NOT NULL DEFAULT 'kg',
    tier1_max_qty REAL NOT NULL DEFAULT 2000.0,
    tier1_price REAL NOT NULL DEFAULT 12.5,
    tier2_max_qty REAL NOT NULL DEFAULT 5000.0,
    tier2_price REAL NOT NULL DEFAULT 11.8,
    tier3_price REAL NOT NULL DEFAULT 11.2,
    avg_lead_days REAL NOT NULL DEFAULT 7.0,
    lead_time_std_days REAL NOT NULL DEFAULT 1.5,
    on_time_rate_pct REAL NOT NULL DEFAULT 96.0,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    UNIQUE(material_id, supplier_code)
);

CREATE TABLE IF NOT EXISTS coproduct_rework_rules (
    rule_id TEXT PRIMARY KEY,
    main_sku_id TEXT NOT NULL,
    main_sku_name TEXT NOT NULL DEFAULT '',
    coproduct_code TEXT NOT NULL,
    coproduct_name TEXT NOT NULL DEFAULT '',
    rule_type TEXT NOT NULL DEFAULT '联副产品',
    output_ratio_pct REAL NOT NULL DEFAULT 5.0,
    rework_recovery_pct REAL NOT NULL DEFAULT 80.0,
    scrap_loss_pct REAL NOT NULL DEFAULT 1.5,
    unit TEXT NOT NULL DEFAULT 'kg',
    unit_value_yuan REAL NOT NULL DEFAULT 0.0,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS inter_plant_transfers (
    transfer_id TEXT PRIMARY KEY,
    from_factory TEXT NOT NULL,
    to_factory TEXT NOT NULL,
    sku_id TEXT NOT NULL,
    sku_name TEXT NOT NULL DEFAULT '',
    transfer_qty REAL NOT NULL DEFAULT 0.0,
    in_transit_qty REAL NOT NULL DEFAULT 0.0,
    lead_time_days INTEGER NOT NULL DEFAULT 2,
    freight_per_unit_yuan REAL NOT NULL DEFAULT 1.8,
    min_shipment_qty REAL NOT NULL DEFAULT 200.0,
    eta_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '在途',
    notes TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS oem_subcontract_orders (
    sub_order_id TEXT PRIMARY KEY,
    vendor_code TEXT NOT NULL,
    vendor_name TEXT NOT NULL,
    sku_id TEXT NOT NULL,
    sku_name TEXT NOT NULL DEFAULT '',
    supply_mode TEXT NOT NULL DEFAULT '客供主料',
    plan_qty REAL NOT NULL DEFAULT 0.0,
    completed_qty REAL NOT NULL DEFAULT 0.0,
    unit_process_fee_yuan REAL NOT NULL DEFAULT 3.5,
    monthly_cap_qty REAL NOT NULL DEFAULT 20000.0,
    due_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '生产中',
    notes TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

-- Wave 4C (M18/M19/M22/M23/M24/M25) 质量/成本/生命周期/物流/设备PM/ESG扩展表
CREATE TABLE IF NOT EXISTS quality_mrb_records (
    mrb_id TEXT PRIMARY KEY,
    inspect_stage TEXT NOT NULL DEFAULT 'FQC',
    batch_no TEXT NOT NULL,
    sku_id TEXT NOT NULL,
    sku_name TEXT NOT NULL DEFAULT '',
    hold_qty REAL NOT NULL DEFAULT 0.0,
    defect_code TEXT NOT NULL DEFAULT '',
    defect_desc TEXT NOT NULL DEFAULT '',
    mrb_disposition TEXT NOT NULL DEFAULT '待评审',
    complaint_ref TEXT NOT NULL DEFAULT '',
    root_cause_8d TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'QA扣留中',
    actor TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sku_cost_variance_ledger (
    sku_id TEXT PRIMARY KEY,
    sku_name TEXT NOT NULL DEFAULT '',
    factory_code TEXT NOT NULL DEFAULT '',
    std_material_cost REAL NOT NULL DEFAULT 0.0,
    std_pack_cost REAL NOT NULL DEFAULT 0.0,
    std_labor_overhead REAL NOT NULL DEFAULT 0.0,
    std_changeover_energy REAL NOT NULL DEFAULT 0.0,
    actual_unit_cost REAL NOT NULL DEFAULT 0.0,
    selling_price_yuan REAL NOT NULL DEFAULT 0.0,
    monthly_sales_qty REAL NOT NULL DEFAULT 0.0,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS npi_eol_lifecycle (
    lifecycle_id TEXT PRIMARY KEY,
    lifecycle_type TEXT NOT NULL DEFAULT 'NPI新品',
    sku_id TEXT NOT NULL,
    sku_name TEXT NOT NULL DEFAULT '',
    replacement_sku_id TEXT NOT NULL DEFAULT '',
    milestone_date TEXT NOT NULL DEFAULT '',
    ramp_up_pct_w1 REAL NOT NULL DEFAULT 30.0,
    ramp_up_pct_w4 REAL NOT NULL DEFAULT 80.0,
    trial_yield_pct REAL NOT NULL DEFAULT 92.0,
    initial_launch_qty REAL NOT NULL DEFAULT 0.0,
    eol_remaining_mat_yuan REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT '爬坡中',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS logistics_dispatch_loads (
    load_id TEXT PRIMARY KEY,
    route_desc TEXT NOT NULL,
    carrier_name TEXT NOT NULL DEFAULT '',
    temp_zone TEXT NOT NULL DEFAULT '常温',
    truck_capacity_cbm REAL NOT NULL DEFAULT 50.0,
    loaded_cbm REAL NOT NULL DEFAULT 0.0,
    truck_capacity_tons REAL NOT NULL DEFAULT 15.0,
    loaded_tons REAL NOT NULL DEFAULT 0.0,
    sla_hours INTEGER NOT NULL DEFAULT 24,
    dispatch_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '待配载',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS equipment_pm_spares (
    equip_id TEXT PRIMARY KEY,
    equip_name TEXT NOT NULL,
    line_code TEXT NOT NULL DEFAULT '',
    factory_code TEXT NOT NULL DEFAULT '',
    pm_cycle_days INTEGER NOT NULL DEFAULT 30,
    next_pm_date TEXT NOT NULL DEFAULT '',
    pm_downtime_hours REAL NOT NULL DEFAULT 4.0,
    mtbf_hours REAL NOT NULL DEFAULT 420.0,
    mttr_hours REAL NOT NULL DEFAULT 2.5,
    critical_spare_name TEXT NOT NULL DEFAULT '',
    spare_on_hand INTEGER NOT NULL DEFAULT 0,
    spare_safety_min INTEGER NOT NULL DEFAULT 2,
    status TEXT NOT NULL DEFAULT '正常',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS esg_carbon_ledger (
    record_id TEXT PRIMARY KEY,
    factory_code TEXT NOT NULL,
    period_month TEXT NOT NULL,
    scope1_gas_tco2e REAL NOT NULL DEFAULT 0.0,
    scope2_elec_tco2e REAL NOT NULL DEFAULT 0.0,
    output_k_cases REAL NOT NULL DEFAULT 1.0,
    green_power_pct REAL NOT NULL DEFAULT 0.0,
    target_intensity_kg REAL NOT NULL DEFAULT 18.0,
    compliance_cert_status TEXT NOT NULL DEFAULT '有效',
    cert_expiry_date TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
