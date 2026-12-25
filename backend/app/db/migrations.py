"""增量数据库迁移引擎：基于列探测幂等执行 ALTER TABLE ADD COLUMN，保障老客户数据库平滑升级。"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

_LOG = logging.getLogger(__name__)

MIGRATIONS: list[tuple[str, str, str]] = [
    # (table_name, column_name, column_def)
    ("sales_history", "uncensored_qty", "REAL"),
    ("sales_history", "clean_batch_id", "TEXT NOT NULL DEFAULT ''"),
    ("ai_clarifications", "action_map_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("auto_plan_schedule", "lock_token", "TEXT NOT NULL DEFAULT ''"),
    ("auto_plan_schedule", "locked_until", "TEXT NOT NULL DEFAULT ''"),
    ("material_inventory", "moq", "REAL NOT NULL DEFAULT 100.0"),
    ("bom_items", "parent_code", "TEXT NOT NULL DEFAULT ''"),
    ("bom_items", "child_type", "TEXT NOT NULL DEFAULT '原料'"),
    ("sales_history", "unit_price", "REAL"),
    ("sales_history", "discount_rate", "REAL NOT NULL DEFAULT 1.0"),
    ("sales_history", "channel_sellout_qty", "REAL"),
    # Wave 2: Agent Harness 可观测性字段
    ("agent_runs", "actor_role", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "tokens_in", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_runs", "tokens_out", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_runs", "fallback_reason", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "verifier_notes", "TEXT NOT NULL DEFAULT ''"),
    # Four Pillars: 知识库规则优先级、有效期与结构化补丁
    ("knowledge_rules", "priority", "INTEGER NOT NULL DEFAULT 50"),
    ("knowledge_rules", "effective_from", "TEXT NOT NULL DEFAULT ''"),
    ("knowledge_rules", "effective_to", "TEXT NOT NULL DEFAULT ''"),
    ("knowledge_rules", "structured_patch_json", "TEXT NOT NULL DEFAULT '{}'"),
    # Batch C: BOM 工艺损耗率
    ("bom_items", "scrap_rate", "REAL NOT NULL DEFAULT 0.0"),
    # Refactor V2: 库存保质期与版本归档元数据
    ("finished_goods_inventory", "min_shelf_life_days", "INTEGER NOT NULL DEFAULT 90"),
    ("material_inventory", "min_shelf_life_days", "INTEGER NOT NULL DEFAULT 90"),
    ("operation_snapshots", "version_name", "TEXT NOT NULL DEFAULT ''"),
    ("operation_snapshots", "module_type", "TEXT NOT NULL DEFAULT 'aps'"),
    ("operation_snapshots", "note", "TEXT NOT NULL DEFAULT ''"),
    # V3.0 阶段二/三：商品经营经济学与物流托盘字段（单价 / 单位成本 / 毛利率 / 箱规 / 整托装箱数）
    ("skus", "unit_price", "REAL NOT NULL DEFAULT 0"),
    ("skus", "unit_cost", "REAL NOT NULL DEFAULT 0"),
    ("skus", "carton_qty", "INTEGER NOT NULL DEFAULT 24"),
    ("skus", "gross_margin", "REAL NOT NULL DEFAULT 0.38"),
    ("skus", "pallet_qty", "INTEGER NOT NULL DEFAULT 50"),
    # V3.1 产销全闭环：工单拖拽指定排程起始日
    ("work_orders", "pinned_start_date", "TEXT NOT NULL DEFAULT ''"),
    # V7.1 缺料受阻工单物料预计到货日 ETA（齐套硬约束贯通工单实体与甘特图左拖拦截）
    ("work_orders", "material_eta_date", "TEXT NOT NULL DEFAULT ''"),
    # V4.0 商用级排产与统一事件沙箱：精细班次起排小时、人工锁单、工序与半成品层级、多工位并发与沙箱候选方案
    ("work_orders", "pinned_start_hour", "REAL"),
    ("work_orders", "is_locked", "INTEGER NOT NULL DEFAULT 0"),
    ("work_orders", "parent_mo_id", "TEXT NOT NULL DEFAULT ''"),
    ("work_orders", "stage_label", "TEXT NOT NULL DEFAULT ''"),
    ("work_orders", "order_level", "TEXT NOT NULL DEFAULT 'FG'"),
    ("production_lines", "parallel_stations", "INTEGER NOT NULL DEFAULT 1"),
    ("production_lines", "aux_resource_code", "TEXT NOT NULL DEFAULT ''"),
    ("routing_operations", "station_count", "INTEGER NOT NULL DEFAULT 1"),
    ("routing_operations", "aux_resource", "TEXT NOT NULL DEFAULT ''"),
    ("bom_items", "stage_name", "TEXT NOT NULL DEFAULT '后道包装'"),
    ("sandbox_sessions", "event_meta_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("sandbox_sessions", "candidates_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("sandbox_sessions", "active_candidate_id", "TEXT NOT NULL DEFAULT ''"),
    # V6.1 停机事件三态语义化：计划检修(PM) / 现场突发故障(BD) / 预测隐患预警(PdM) + 恢复/降速生命周期
    ("downtime_events", "event_category", "TEXT NOT NULL DEFAULT 'PM'"),
    ("downtime_events", "status", "TEXT NOT NULL DEFAULT 'active'"),
    ("downtime_events", "degraded_speed_pct", "INTEGER NOT NULL DEFAULT 100"),
    ("downtime_events", "source", "TEXT NOT NULL DEFAULT 'CMMS/设备维保计划'"),
    # v14.2 WP-04：因子贡献按需求版本隔离，天气/白盒因子写入必须带 version
    ("factor_contributions", "version", "TEXT NOT NULL DEFAULT ''"),
    ("local_users", "must_change_password", "INTEGER NOT NULL DEFAULT 0"),
    # v14.2 WP-15：统一 system_seed_flags 语义列（applied_at 为标准列，保留 done_at 兼容旧代码）
    ("system_seed_flags", "applied_at", "TEXT NOT NULL DEFAULT ''"),
    ("system_seed_flags", "done_at", "TEXT NOT NULL DEFAULT ''"),
    # v15.1 Stage 1: 全可配置自治调度/通知/超时自动合并 + 计划分支回执
    ("auto_plan_schedule", "run_times_json", "TEXT NOT NULL DEFAULT '[\"06:30\"]'"),
    ("auto_plan_schedule", "run_weekdays_json", "TEXT NOT NULL DEFAULT '[1,2,3,4,5]'"),
    ("auto_plan_schedule", "timezone", "TEXT NOT NULL DEFAULT 'Asia/Shanghai'"),
    ("auto_plan_schedule", "notify_mode", "TEXT NOT NULL DEFAULT 'scheduled_window'"),
    ("auto_plan_schedule", "notify_time", "TEXT NOT NULL DEFAULT '08:30'"),
    ("auto_plan_schedule", "quiet_hours_start", "TEXT NOT NULL DEFAULT '22:00'"),
    ("auto_plan_schedule", "quiet_hours_end", "TEXT NOT NULL DEFAULT '08:00'"),
    ("auto_plan_schedule", "notify_channels_json", "TEXT NOT NULL DEFAULT '[\"in_app\"]'"),
    ("auto_plan_schedule", "remind_before_auto_merge_minutes", "INTEGER NOT NULL DEFAULT 30"),
    ("auto_plan_schedule", "escalate_after_minutes", "INTEGER NOT NULL DEFAULT 180"),
    ("auto_plan_schedule", "escalate_target_role", "TEXT NOT NULL DEFAULT '管理层'"),
    ("autonomy_policy", "auto_merge_delay_minutes", "INTEGER NOT NULL DEFAULT 120"),
    ("autonomy_policy", "auto_merge_clock_mode", "TEXT NOT NULL DEFAULT 'work_hours_only'"),
    ("autonomy_policy", "auto_merge_work_start", "TEXT NOT NULL DEFAULT '08:30'"),
    ("autonomy_policy", "auto_merge_work_end", "TEXT NOT NULL DEFAULT '18:00'"),
    ("autonomy_policy", "auto_merge_risk_ceiling", "TEXT NOT NULL DEFAULT 'low_only'"),
    ("autonomy_policy", "revert_window_hours", "INTEGER NOT NULL DEFAULT 48"),
    ("autonomy_policy", "max_auto_merges_per_day", "INTEGER NOT NULL DEFAULT 3"),
    ("autonomy_policy", "trust_window_days", "INTEGER NOT NULL DEFAULT 14"),
    ("autonomy_policy", "trust_min_samples", "INTEGER NOT NULL DEFAULT 10"),
    ("autonomy_policy", "trust_adoption_threshold", "REAL NOT NULL DEFAULT 0.90"),
    ("auto_plan_runs", "branch_id", "TEXT NOT NULL DEFAULT ''"),
    ("auto_plan_runs", "impact_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("auto_plan_runs", "merged_version_id", "TEXT NOT NULL DEFAULT ''"),
    ("ai_clarifications", "branch_id", "TEXT NOT NULL DEFAULT ''"),
    ("ai_clarifications", "impact_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("ai_clarifications", "auto_option", "TEXT NOT NULL DEFAULT ''"),
    # v15.1 Stage 3: WP-04 模型安全库存 & WP-05 原料批次 FEFO
    ("safety_stock_schedules", "source", "TEXT NOT NULL DEFAULT 'model'"),
    ("safety_stock_schedules", "calc_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("safety_stock_schedules", "expires_at", "TEXT NOT NULL DEFAULT ''"),
]

INDEX_STATEMENTS: list[str] = [
    "CREATE INDEX IF NOT EXISTS idx_sales_sku_wk_dup ON sales_history(sku_id, week_start, is_duplicate)",
    "CREATE INDEX IF NOT EXISTS idx_fb_ver_sku_wk ON forecast_baseline(version, sku_id, week_start)",
    "CREATE INDEX IF NOT EXISTS idx_wo_line_due ON work_orders(line_code, due_date)",
    "CREATE INDEX IF NOT EXISTS idx_ewi_status_sku_wk ON event_weekly_impacts(status, sku_id, week_start)",
]


def _table_columns(conn: Any, table_name: str) -> set[str]:
    from backend.app.db.adapter import table_columns

    return set(table_columns(conn, table_name))


def ensure_v4_schema_columns(conn: Any) -> None:
    """运行期防御性列迁移：只读连接下立即返回（WP-D3），写连接下按需补列避免旧库 500。"""
    try:
        qrow = conn.execute("PRAGMA query_only").fetchone()
        if qrow is not None and int(qrow[0] or 0) == 1:
            return
    except Exception:
        pass
    v4_cols = [
        ("work_orders", "pinned_start_date", "TEXT NOT NULL DEFAULT ''"),
        ("work_orders", "pinned_start_hour", "REAL"),
        ("work_orders", "is_locked", "INTEGER NOT NULL DEFAULT 0"),
        ("work_orders", "parent_mo_id", "TEXT NOT NULL DEFAULT ''"),
        ("work_orders", "stage_label", "TEXT NOT NULL DEFAULT ''"),
        ("work_orders", "order_level", "TEXT NOT NULL DEFAULT 'FG'"),
        ("work_orders", "station_slot", "INTEGER NOT NULL DEFAULT 1"),
        ("work_orders", "overlap_ratio", "REAL NOT NULL DEFAULT 0.35"),
        ("work_orders", "ss_borrow_qty", "REAL NOT NULL DEFAULT 0.0"),
        ("work_orders", "ss_replenish_date", "TEXT NOT NULL DEFAULT ''"),
        ("work_orders", "partial_deliver_qty", "REAL NOT NULL DEFAULT 0.0"),
        ("work_orders", "backorder_qty", "REAL NOT NULL DEFAULT 0.0"),
        ("work_orders", "manual_override_note", "TEXT NOT NULL DEFAULT ''"),
        ("production_lines", "parallel_stations", "INTEGER NOT NULL DEFAULT 1"),
        ("production_lines", "aux_resource_code", "TEXT NOT NULL DEFAULT ''"),
        ("production_lines", "continuous_ops", "INTEGER NOT NULL DEFAULT 0"),
        ("production_lines", "rest_weekday", "INTEGER NOT NULL DEFAULT 6"),
        ("sandbox_sessions", "event_meta_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("sandbox_sessions", "candidates_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("sandbox_sessions", "active_candidate_id", "TEXT NOT NULL DEFAULT ''"),
        ("downtime_events", "event_category", "TEXT NOT NULL DEFAULT 'PM'"),
        ("downtime_events", "status", "TEXT NOT NULL DEFAULT 'active'"),
        ("downtime_events", "degraded_speed_pct", "INTEGER NOT NULL DEFAULT 100"),
        ("downtime_events", "source", "TEXT NOT NULL DEFAULT 'CMMS/设备维保计划'"),
    ]
    for tbl, col, col_def in v4_cols:
        try:
            cols = _table_columns(conn, tbl)
            if cols and col not in cols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {col_def}")
        except Exception as exc:
            _LOG.warning("ensure_v4_schema_columns add %s.%s skipped: %s", tbl, col, exc)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS safety_stock_borrows (
                borrow_id TEXT PRIMARY KEY,
                mo_id TEXT NOT NULL,
                sku_id TEXT NOT NULL,
                sku_name TEXT NOT NULL DEFAULT '',
                line_code TEXT NOT NULL DEFAULT '',
                plan_date TEXT NOT NULL DEFAULT '',
                demand_qty REAL NOT NULL DEFAULT 0.0,
                scheduled_prod_qty REAL NOT NULL DEFAULT 0.0,
                borrowed_ss_qty REAL NOT NULL DEFAULT 0.0,
                remaining_ss_qty REAL NOT NULL DEFAULT 0.0,
                remaining_dos_days REAL NOT NULL DEFAULT 0.0,
                replenish_date TEXT NOT NULL DEFAULT '',
                replenish_mo_id TEXT NOT NULL DEFAULT '',
                actor TEXT NOT NULL DEFAULT '排程员',
                reason TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT '已生效',
                created_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
    except Exception as exc:
        _LOG.warning("ensure_v4_schema_columns create safety_stock_borrows skipped: %s", exc)


def run_migrations(conn: sqlite3.Connection) -> list[str]:
    """安全幂等地为已存在表补充新列，并设置默认自治阈值校准与内置本地角色账号。"""
    applied: list[str] = []
    for tbl, col, col_def in MIGRATIONS:
        cols = _table_columns(conn, tbl)
        if not cols or col in cols:
            continue
        conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {col_def}")
        applied.append(f"{tbl}.{col}")

    # 初始化本地演示/单企业角色切换账号（无外部依赖，直接复用 owner_role 体系）
    default_users = [
        ("U-ADMIN", "admin", "张厂长（全局管理）", "管理层"),
        ("U-DATA", "data_mgr", "李敏（数据治理）", "数据管理员"),
        ("U-PLAN", "planner", "陈雪（需求计划员）", "需求计划员"),
        ("U-SCHED", "scheduler", "王磊（排程主管）", "排程主管"),
    ]
    for uid, uname, dname, role in default_users:
        if not conn.execute("SELECT 1 FROM local_users WHERE user_id = ?", (uid,)).fetchone():
            conn.execute(
                "INSERT INTO local_users (user_id, username, display_name, role, password_hash, is_active, created_at) VALUES (?,?,?,?,'local-auth',1,'2026-12-09')",
                (uid, uname, dname, role),
            )
    # 初始化可配置的加班与成本核算参数（可由配置页或企业知识库规则文档自动覆盖，消除 S&OP/APS 硬编码冲突）
    default_constraints = [
        ("允许周末加班", "软约束", 1.0, "开关", "控制 APS 在开启加班时是否允许非工作日排产（1=允许，0=禁止）", 1, 1, "支持由企业制度文档自动覆写"),
        ("周末加班工时上限", "软约束", 4.0, "小时/日", "非工作日（周末/休息日）单日最大加班上限，防止按整班白送产能", 1, 1, "支持按企业制度配置与文档提取"),
        ("加班综合费率", "成本参数", 1240.0, "元/小时", "S&OP 与 APS 统一口径的加班小时综合成本（人工+能耗）", 1, 1, "消除 S&OP 与 APS 费率不一致"),
        ("外协单件成本", "成本参数", 40.0, "元/箱", "S&OP 外协扩能场景的单箱委外加工成本基准", 1, 1, "可按企业实际合同价配置"),
        ("延交沟通折扣成本", "成本参数", 7.5, "元/箱", "S&OP 需求延交场景的单箱客户补偿/折扣估算基准", 1, 1, "可按企业客户协议配置"),
        ("夜班日增工时", "成本参数", 4.0, "小时/日", "单条产线增开夜班时每日净增可用工时基准", 1, 1, "推演与扩能统一口径"),
        ("夜班周增成本", "成本参数", 8500.0, "元/周", "单条产线增开夜班的每周班组增量成本基准", 1, 1, "推演与扩能统一口径"),
    ]
    for item_name, itype, val_num, unit, desc, editable, enabled, note in default_constraints:
        if not conn.execute("SELECT 1 FROM aps_constraints WHERE item_name = ?", (item_name,)).fetchone():
            conn.execute(
                """
                INSERT INTO aps_constraints
                (item_name, item_type, value_num, unit, description, is_editable, is_enabled, impact_note)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (item_name, itype, val_num, unit, desc, editable, enabled, note),
            )

    # 初始化统一异常提醒规则表与消息通知状态表（兼容 SQLite 与 PostgreSQL）
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS alert_rules (
            id INTEGER PRIMARY KEY,
            load_warn_pct REAL NOT NULL DEFAULT 95.0,
            inventory_min_days REAL NOT NULL DEFAULT 7.0,
            forecast_drift_pct REAL NOT NULL DEFAULT 15.0,
            notify_material_shortage INTEGER NOT NULL DEFAULT 1,
            notify_data_anomaly INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    if not conn.execute("SELECT 1 FROM alert_rules WHERE id = 1").fetchone():
        conn.execute(
            """
            INSERT INTO alert_rules
            (id, load_warn_pct, inventory_min_days, forecast_drift_pct, notify_material_shortage, notify_data_anomaly, updated_at)
            VALUES (1, 95.0, 7.0, 15.0, 1, 1, '')
            """
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_states (
            notif_key TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'unread',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    for idx_sql in INDEX_STATEMENTS:
        from backend.app.db.adapter import safe_execute_optional

        safe_execute_optional(conn, idx_sql)
    from backend.app.db.adapter import get_dialect

    _sanitize_legacy_dirty_records(conn)
    _backfill_inventory_shelf_life(conn)
    _backfill_demo_aps_samples(conn)
    _ensure_v3_phase3_schema(conn)
    _ensure_v32_ssot_and_kb_seeds(conn)
    ensure_v15_stage1_schema(conn)
    ensure_v15_stage3_schema(conn)
    ensure_v15_2_industrial_schema(conn)
    try:
        from backend.app.services import consensus, planning_policy

        planning_policy.ensure_planning_policy_seeded(conn)
        consensus.ensure_commercial_seed(conn)
    except Exception as exc:
        _LOG.warning("run_migrations seed planning_policy/consensus skipped: %s", exc)

    if get_dialect(conn) == "sqlite":
        conn.execute("PRAGMA user_version = 6")
    return applied


def ensure_v15_stage1_schema(conn: Any) -> None:
    """v15.1 Stage 1 幂等建表与列补齐（plan_branches / autonomy_rules / decision_outcomes）。"""
    conn.execute(
        """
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
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_plan_branches_status_created ON plan_branches(status, created_at DESC)")
    conn.execute(
        """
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
        )
        """
    )
    conn.execute(
        """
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
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_decision_outcomes_created ON decision_outcomes(created_at DESC)")

    for tbl, col, col_def in MIGRATIONS:
        if tbl not in ("auto_plan_schedule", "autonomy_policy", "auto_plan_runs", "ai_clarifications"):
            continue
        cols = _table_columns(conn, tbl)
        if not cols or col in cols:
            continue
        try:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {col_def}")
        except Exception as exc:
            _LOG.warning("ensure_v15_stage1_schema skip %s.%s: %s", tbl, col, exc)


_STAGE3_ENSURED_DBS: set[str] = set()
_V15_2_ENSURED_DBS: set[str] = set()


def _mig_db_key(conn: Any) -> str:
    import os

    return os.environ.get("PLATFORM_DB_PATH") or os.environ.get("DATABASE_URL") or str(id(conn))


def ensure_v15_stage3_schema(conn: Any) -> None:
    """v15.1 Stage 3 幂等建表与列补齐（按库路径记忆，兼容测试克隆库）。"""
    db_key = _mig_db_key(conn)
    if db_key in _STAGE3_ENSURED_DBS:
        return
    conn.execute(
        """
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
        )
        """
    )
    conn.execute(
        """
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
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_material_lots_mat_exp ON material_lots(material_id, expire_date ASC)")

    ss_cols = _table_columns(conn, "safety_stock_schedules")
    if ss_cols:
        for col, col_def in (
            ("source", "TEXT NOT NULL DEFAULT 'model'"),
            ("calc_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("expires_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in ss_cols:
                try:
                    conn.execute(f"ALTER TABLE safety_stock_schedules ADD COLUMN {col} {col_def}")
                except Exception as exc:
                    _LOG.warning("ensure_v15_stage3_schema skip safety_stock_schedules.%s: %s", col, exc)
    _STAGE3_ENSURED_DBS.add(db_key)
    ensure_v15_2_industrial_schema(conn)


def ensure_v15_2_industrial_schema(conn: Any) -> None:
    """v15.2 工业级升级幂等迁移：三层节拍联动 + DDMRP 三色带 + 绿区静默微调日志。"""
    db_key = _mig_db_key(conn)
    if db_key in _V15_2_ENSURED_DBS:
        return
    # 1. processes: 工艺综合效率系数与更新时间
    proc_cols = _table_columns(conn, "processes")
    if proc_cols:
        for col, col_def in (
            ("process_eff_factor", "REAL NOT NULL DEFAULT 1.0"),
            ("updated_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in proc_cols:
                try:
                    conn.execute(f"ALTER TABLE processes ADD COLUMN {col} {col_def}")
                except Exception as exc:
                    _LOG.warning("ensure_v15_2 add processes.%s skipped: %s", col, exc)

    # 2. sku_line_rates: 关联工艺编码、SKU 成熟度系数、手工覆写开关
    slr_cols = _table_columns(conn, "sku_line_rates")
    if slr_cols:
        for col, col_def in (
            ("process_code", "TEXT NOT NULL DEFAULT ''"),
            ("sku_maturity_factor", "REAL NOT NULL DEFAULT 1.0"),
            ("manual_rate_override", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col not in slr_cols:
                try:
                    conn.execute(f"ALTER TABLE sku_line_rates ADD COLUMN {col} {col_def}")
                except Exception as exc:
                    _LOG.warning("ensure_v15_2 add sku_line_rates.%s skipped: %s", col, exc)

        # 回填 process_code 并反推初始 sku_maturity_factor，保持基准 net_rate 100% 不漂移
        if proc_cols:
            try:
                proc_rows = conn.execute(
                    "SELECT process_code, category, default_rate, COALESCE(process_eff_factor, 1.0) AS process_eff_factor FROM processes"
                ).fetchall()
                proc_by_cat = {str(r["category"]): dict(r) for r in proc_rows if r["category"]}
                need_fill = conn.execute(
                    """
                    SELECT r.sku_id, r.line_code, r.net_rate, r.eff_factor, COALESCE(s.category, '') AS category
                    FROM sku_line_rates r
                    LEFT JOIN skus s ON s.sku_id = r.sku_id
                    WHERE COALESCE(r.process_code, '') = ''
                    """
                ).fetchall()
                for row in need_fill:
                    cat = str(row["category"] or "")
                    proc = proc_by_cat.get(cat)
                    if not proc:
                        continue
                    pcode = str(proc["process_code"])
                    base_r = max(1.0, float(proc["default_rate"] or 100.0))
                    peff = max(0.1, float(proc["process_eff_factor"] or 1.0))
                    leff = max(0.1, float(row["eff_factor"] or 1.0))
                    cur_net = max(1.0, float(row["net_rate"] or base_r))
                    mat_f = round(min(3.0, max(0.25, cur_net / (base_r * peff * leff))), 4)
                    conn.execute(
                        "UPDATE sku_line_rates SET process_code = ?, sku_maturity_factor = ? WHERE sku_id = ? AND line_code = ?",
                        (pcode, mat_f, str(row["sku_id"]), str(row["line_code"])),
                    )
            except Exception as exc:
                _LOG.warning("ensure_v15_2 backfill sku_line_rates skipped: %s", exc)

    # 3. safety_stock_schedules: DDMRP 红/黄/绿三色浮动缓冲带列
    ss_cols = _table_columns(conn, "safety_stock_schedules")
    if ss_cols:
        for col, col_def in (
            ("red_min_qty", "REAL NOT NULL DEFAULT 0"),
            ("yellow_reorder_qty", "REAL NOT NULL DEFAULT 0"),
            ("green_max_qty", "REAL NOT NULL DEFAULT 0"),
        ):
            if col not in ss_cols:
                try:
                    conn.execute(f"ALTER TABLE safety_stock_schedules ADD COLUMN {col} {col_def}")
                except Exception as exc:
                    _LOG.warning("ensure_v15_2 add safety_stock_schedules.%s skipped: %s", col, exc)

    # 4. autonomy_green_digest: 绿区全自动静默微调日志
    try:
        conn.execute(
            """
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
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_autonomy_green_digest_date ON autonomy_green_digest(digest_date DESC, id DESC)"
        )
    except Exception as exc:
        _LOG.warning("ensure_v15_2 create autonomy_green_digest skipped: %s", exc)
    _V15_2_ENSURED_DBS.add(db_key)


def _ensure_v3_phase3_schema(conn: Any) -> None:
    """幂等建表并补齐 V3.0 阶段三业财、多仓、运费矩阵与替代料持久化表结构。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS warehouses (
            warehouse_code TEXT PRIMARY KEY,
            warehouse_name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'RDC',
            region TEXT NOT NULL DEFAULT '',
            capacity_cases REAL NOT NULL DEFAULT 10000,
            freight_per_truck REAL NOT NULL DEFAULT 10000,
            cases_per_truck REAL NOT NULL DEFAULT 1500,
            is_active INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS freight_matrix (
            from_warehouse_code TEXT NOT NULL,
            to_warehouse_code TEXT NOT NULL,
            freight_per_truck REAL NOT NULL DEFAULT 10500,
            cases_per_truck REAL NOT NULL DEFAULT 1500,
            lead_time_days INTEGER NOT NULL DEFAULT 2,
            unit_freight_yuan REAL NOT NULL DEFAULT 7.0,
            PRIMARY KEY (from_warehouse_code, to_warehouse_code)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_line_rates (
            sku_id TEXT NOT NULL,
            line_code TEXT NOT NULL,
            net_rate REAL NOT NULL DEFAULT 60.0,
            eff_factor REAL NOT NULL DEFAULT 1.0,
            is_primary INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (sku_id, line_code)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS line_daily_calendar (
            line_code TEXT NOT NULL,
            plan_date TEXT NOT NULL,
            shift_mode TEXT NOT NULL DEFAULT 'standard',
            base_hours REAL NOT NULL DEFAULT 8.0,
            overtime_hours REAL NOT NULL DEFAULT 0.0,
            is_off INTEGER NOT NULL DEFAULT 0,
            overtime_cost_rate REAL NOT NULL DEFAULT 1240.0,
            notes TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (line_code, plan_date)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS shortage_allocations (
            sku_id TEXT NOT NULL,
            channel_name TEXT NOT NULL,
            priority_rank INTEGER NOT NULL DEFAULT 1,
            share_pct REAL NOT NULL DEFAULT 25.0,
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (sku_id, channel_name)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sku_consensus_overrides (
            version TEXT NOT NULL,
            week_start TEXT NOT NULL,
            sku_id TEXT NOT NULL,
            override_qty REAL NOT NULL DEFAULT 0.0,
            note TEXT NOT NULL DEFAULT '',
            updated_by TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (version, week_start, sku_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS planning_policies (
            id INTEGER PRIMARY KEY,
            template_code TEXT NOT NULL DEFAULT 'fmcg_standard',
            policy_json TEXT NOT NULL DEFAULT '{}',
            updated_by TEXT NOT NULL DEFAULT '系统默认',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sandbox_sessions (
            session_id TEXT PRIMARY KEY,
            factory TEXT NOT NULL DEFAULT 'all',
            actor TEXT NOT NULL DEFAULT '计划员',
            ops_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            expires_at TEXT NOT NULL DEFAULT ''
        )
        """
    )

    # 幂等补齐运费矩阵种子（华南东莞总仓 / 华东嘉兴中转仓 / 华北天津分仓）
    fm_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM freight_matrix").fetchone()["c"])
    if fm_cnt == 0:
        routes = [
            ("WH-DG", "WH-JX", 10500.0, 1500.0, 2, 7.0),
            ("WH-JX", "WH-DG", 10500.0, 1500.0, 2, 7.0),
            ("WH-DG", "WH-TJ", 13800.0, 1500.0, 3, 9.2),
            ("WH-TJ", "WH-DG", 13800.0, 1500.0, 3, 9.2),
            ("WH-JX", "WH-TJ", 8800.0, 1500.0, 2, 5.87),
            ("WH-TJ", "WH-JX", 8800.0, 1500.0, 2, 5.87),
        ]
        for r in routes:
            conn.execute(
                """
                INSERT INTO freight_matrix
                (from_warehouse_code, to_warehouse_code, freight_per_truck, cases_per_truck, lead_time_days, unit_freight_yuan)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(from_warehouse_code, to_warehouse_code) DO NOTHING
                """,
                r,
            )

    # 幂等回填 SKU 毛利率与托盘装箱系数
    sku_cols = _table_columns(conn, "skus")
    if {"unit_price", "unit_cost", "gross_margin", "pallet_qty"}.issubset(sku_cols):
        conn.execute(
            """
            UPDATE skus
            SET gross_margin = ROUND((unit_price - unit_cost) / unit_price, 4)
            WHERE unit_price > 0 AND unit_cost > 0 AND (gross_margin <= 0 OR ABS(gross_margin - 0.38) < 1e-6)
            """
        )
        conn.execute(
            """
            UPDATE skus
            SET pallet_qty = CASE WHEN category LIKE '%礼盒%' THEN 40 ELSE 50 END
            WHERE pallet_qty IS NULL OR pallet_qty <= 0
            """
        )

    # 清理历史上两对结构与数据完全重复的冗余表：统一保留 warehouse_sku_stock / material_alternates 单一真值源
    try:
        conn.execute("DROP TABLE IF EXISTS warehouse_inventory")
        conn.execute("DROP TABLE IF EXISTS alternate_bom")
    except Exception as exc:
        _LOG.warning("drop legacy redundant tables skipped: %s", exc)

def _backfill_demo_aps_samples(conn: Any) -> None:
    """幂等补齐演示所需的多工序静置与第二张 Day 1 冻结工单，不改动库存缺口 / 排程冲突 / OTD 口径。"""
    from backend.app.services.aps_cpsat import DEFAULT_ROUTING_OPS, ensure_routing_and_matrix_seeded

    try:
        ensure_routing_and_matrix_seeded(conn)
    except Exception:
        return

    # 1) 把新增的多工序路线回填到已生效排程的 item_json，保证 /aps/overview 正式计划可直接展示白盒依据
    for sku_id in ("SKU-1001", "SKU-1007"):
        ops = sorted(
            [op for op in DEFAULT_ROUTING_OPS if op[0] == sku_id],
            key=lambda op: op[1],
        )
        if len(ops) < 2:
            continue
        pre, post = ops[0], ops[-1]
        note = f"前道 {pre[3]}({pre[2]}) + 静置 {pre[5]}h → 后道 {post[3]}({post[2]})"
        try:
            rows = conn.execute(
                "SELECT mo_id, item_json FROM active_aps_schedule WHERE sku_id = ?",
                (sku_id,),
            ).fetchall()
        except Exception:
            rows = []
        for row in rows:
            try:
                item = json.loads(str(row["item_json"] or "{}"))
            except (TypeError, ValueError):
                item = {}
            if not isinstance(item, dict) or item.get("multi_stage_note"):
                continue
            item["multi_stage_note"] = note
            conn.execute(
                "UPDATE active_aps_schedule SET item_json = ? WHERE mo_id = ?",
                (json.dumps(item, ensure_ascii=False), str(row["mo_id"])),
            )

    # 2) 第二张冻结工单：Day 1 L2 首单 MO-2612-007。使用标记位保证只播种一次，后续人工解冻不会被重复覆盖。
    marker = "demo_seed:second_day1_frozen"
    if conn.execute("SELECT 1 FROM system_kv WHERE k = ?", (marker,)).fetchone():
        return
    wo = conn.execute(
        "SELECT is_frozen, freeze_note FROM work_orders WHERE mo_id = 'MO-2612-007'"
    ).fetchone()
    if not wo:
        return
    if int(wo["is_frozen"] or 0) == 0:
        freeze_note = "已开工，冻结期内不重排（Day 1 L2 首单）"
        conn.execute(
            "UPDATE work_orders SET is_frozen = 1, freeze_note = ? WHERE mo_id = 'MO-2612-007'",
            (freeze_note,),
        )
        active = conn.execute(
            "SELECT item_json FROM active_aps_schedule WHERE mo_id = 'MO-2612-007'"
        ).fetchone()
        if active:
            try:
                item = json.loads(str(active["item_json"] or "{}"))
            except (TypeError, ValueError):
                item = {}
            if isinstance(item, dict):
                item["is_frozen"] = 1
                item["freeze_note"] = freeze_note
                conn.execute(
                    "UPDATE active_aps_schedule SET is_frozen = 1, item_json = ? WHERE mo_id = 'MO-2612-007'",
                    (json.dumps(item, ensure_ascii=False),),
                )
    conn.execute(
        "INSERT INTO system_kv (k, val, updated_at) VALUES (?, '1', ?)",
        (marker, "2026-12-14"),
    )


def _backfill_inventory_shelf_life(conn: Any) -> None:
    """把成品/原料默认 90 天的保质期补齐为真实差异化天数（幂等，仅覆盖仍为默认值的行）。"""
    from backend.app.services.shelf_life import material_min_shelf_life, sku_min_shelf_life

    try:
        fg_rows = conn.execute(
            """
            SELECT f.sku_id, COALESCE(s.category, '') AS category, f.min_shelf_life_days
            FROM finished_goods_inventory f
            LEFT JOIN skus s ON s.sku_id = f.sku_id
            """
        ).fetchall()
    except Exception:
        fg_rows = []
    for r in fg_rows:
        cur = int(r["min_shelf_life_days"] or 0)
        if cur not in (0, 90):
            continue
        val = sku_min_shelf_life(str(r["sku_id"]), str(r["category"] or ""))
        if val != cur:
            conn.execute(
                "UPDATE finished_goods_inventory SET min_shelf_life_days = ? WHERE sku_id = ?",
                (val, str(r["sku_id"])),
            )

    try:
        mat_rows = conn.execute(
            "SELECT material_id, material_type, min_shelf_life_days FROM material_inventory"
        ).fetchall()
    except Exception:
        mat_rows = []
    for r in mat_rows:
        cur = int(r["min_shelf_life_days"] or 0)
        if cur not in (0, 90):
            continue
        val = material_min_shelf_life(str(r["material_id"]), str(r["material_type"] or ""))
        if val != cur:
            conn.execute(
                "UPDATE material_inventory SET min_shelf_life_days = ? WHERE material_id = ?",
                (val, str(r["material_id"])),
            )


def _sanitize_legacy_dirty_records(conn: Any) -> None:
    """幂等清洗存量数据库中的截断标题、重复规则与工程黑话，保证前台展示始终干净专业。"""
    import re

    # 读取动态产线中文名映射（L4 -> 礼盒线）
    line_map: dict[str, str] = {}
    try:
        for row in conn.execute("SELECT line_code, line_name FROM production_lines").fetchall():
            lc = str(row["line_code"] or "").strip().upper()
            ln = re.sub(r"^L\d+\s*", "", str(row["line_name"] or "").strip(), flags=re.IGNORECASE).strip()
            if lc and ln:
                line_map[lc] = ln
    except Exception:
        line_map = {}

    def _clean_text(txt: str) -> str:
        out = txt or ""
        for lc, ln in line_map.items():
            out = re.sub(rf"(?<![A-Za-z0-9]){re.escape(lc)}(?![A-Za-z0-9])\s*(?:{re.escape(ln)})?", ln, out)
        out = re.sub(r"^(?:AI\s*建议[：:]\s*)+", "", out.strip())
        return out

    # 1. 修复截断/重复/带编号的 knowledge_rules
    exact_rule_fixes: dict[str, tuple[str, str]] = {
        "KB-015": (
            f"{line_map.get('L4', '礼盒线')}禁止加班，敏感品项排在班次最后并做 60 分钟深层清洗",
            f"{line_map.get('L4', '礼盒线')}不安排加班；含花生、坚果与乳制品工单排在班次最后并执行 60 分钟深层清洗隔离",
        ),
        "KB-023": (
            "启用多模型融合预测（3 折滚动回测自动择优）",
            "自动融合多类预测模型，按历史回测准确度动态加权输出",
        ),
        "KB-024": (
            "拉宽旺季备货安全上限系数至 1.50（防断货导向）",
            "旺季期间适度放宽安全备货上限，降低热销品缺货风险",
        ),
        "KB-025": (
            "敏感品项排在班次最后并预留 45 分钟深层清洗隔离",
            "含过敏原或乳制品工单自动排在班次最后，并预留 45 分钟深层清洗时间",
        ),
    }
    try:
        for rid, (new_desc, new_act) in exact_rule_fixes.items():
            row = conn.execute("SELECT description, action FROM knowledge_rules WHERE rule_id = ?", (rid,)).fetchone()
            if not row:
                continue
            cur_d = str(row["description"] or "")
            if any(bad in cur_d for bad in ("L4", "Global-LGBM", "P90", "CIP", "（3 ", "时长 4")):
                conn.execute(
                    "UPDATE knowledge_rules SET description = ?, action = ? WHERE rule_id = ?",
                    (new_desc, new_act, rid),
                )
        # 去重：KB-026 若与 KB-025 均为 45 分钟清洗隔离规则，自动归档为已合并避免重复展示
        r25 = conn.execute("SELECT status FROM knowledge_rules WHERE rule_id = 'KB-025'").fetchone()
        r26 = conn.execute("SELECT description, status FROM knowledge_rules WHERE rule_id = 'KB-026'").fetchone()
        if r25 and r26 and str(r26["status"]) == "生效" and "45" in str(r26["description"] or "") and ("CIP" in str(r26["description"] or "") or "清洗" in str(r26["description"] or "")):
            conn.execute(
                "UPDATE knowledge_rules SET status = '已合并', notes = '与 KB-025 清洗隔离规则同义，系统已自动去重合并' WHERE rule_id = 'KB-026'"
            )
    except Exception as exc:
        _LOG.warning("_sanitize_legacy_dirty_records knowledge_rules skipped: %s", exc)

    # 2. 清洗 review_todos 中的工程黑话、重复前缀与产线代号
    try:
        rows = conn.execute("SELECT todo_id, title, ai_advice FROM review_todos").fetchall()
        for r in rows:
            tid = str(r["todo_id"])
            t0 = str(r["title"] or "")
            a0 = str(r["ai_advice"] or "")
            t1 = _clean_text(t0)
            a1 = _clean_text(a0)
            for old, new in (
                ("POS 重复回传", "销售单据重复回传"),
                ("TFT 训练超时降级", "复杂预测模型超时已自动兜底"),
                ("沿用上版 LightGBM 结果", "已自动沿用稳定基线模型结果"),
                ("超 3σ", "超出异常尖峰阈值"),
                ("3σ", "异常尖峰阈值"),
            ):
                t1 = t1.replace(old, new)
                a1 = a1.replace(old, new)
            if t1 != t0 or a1 != a0:
                conn.execute(
                    "UPDATE review_todos SET title = ?, ai_advice = ? WHERE todo_id = ?",
                    (t1, a1, tid),
                )
    except Exception as exc:
        _LOG.warning("_sanitize_legacy_dirty_records review_todos skipped: %s", exc)


def _ensure_v32_ssot_and_kb_seeds(conn: Any) -> None:
    """V3.2 统一成品单位为「箱」、播种差异化 SKU×产线工艺节拍，并补齐企业真实业务知识库切片。"""
    from backend.app.config import get_settings
    from backend.app.db.connection import now_iso

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS system_seed_flags (
            flag_key TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT '',
            done_at TEXT NOT NULL DEFAULT ''
        )
        """
    )

    if get_settings().bootstrap_mode == "blank":
        # blank 模式下仅创建索引与空表结构，严禁写入食品演示文档、SKU 单位覆盖或演示节拍
        v1254_indexes = [
            ("ix_sales_history_cat_wk", "sales_history", "category, week_start"),
            ("ix_forecast_baseline_ver_cat_wk", "forecast_baseline", "version, category, week_start"),
            ("ix_work_orders_fac_line_due", "work_orders", "factory_code, line_code, due_date"),
            ("ix_active_aps_fac_line_start", "active_aps_schedule", "factory_code, line_code, start_date"),
            ("ix_sales_orders_sku_due_status", "sales_orders", "sku_id, due_date, status"),
            ("ix_audit_logs_time", "audit_logs", "logged_at DESC"),
            ("ix_audit_logs_action_time", "audit_logs", "action_type, logged_at DESC"),
        ]
        for idx_name, tbl_name, cols in v1254_indexes:
            try:
                conn.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl_name}({cols})")
            except Exception as exc:
                _LOG.warning("skip index %s on %s: %s", idx_name, tbl_name, exc)
        try:
            from backend.app.services.aps_enterprise_constraints import ensure_v13_tables
            ensure_v13_tables(conn, seed_demo=False)
        except Exception as exc:
            _LOG.warning("ensure_v13_tables skipped: %s", exc)
        return

    # 1. 全站成品计量单位统一为「箱」（一次性幂等迁移，绝不覆写后续用户编辑的 skus.unit）
    try:
        unit_done = conn.execute(
            "SELECT 1 FROM system_seed_flags WHERE flag_key = 'v32_unit_normalized_v1'"
        ).fetchone()
        if not unit_done:
            conn.execute("UPDATE skus SET unit = '箱' WHERE unit IS NULL OR TRIM(unit) IN ('', '件')")
            conn.execute("UPDATE aps_constraints SET unit = '元/箱' WHERE unit = '元/件'")
            conn.execute("UPDATE review_todos SET title = REPLACE(title, ' 件', ' 箱'), ai_advice = REPLACE(ai_advice, ' 件', ' 箱')")
            ts = now_iso()
            conn.execute(
                "INSERT INTO system_seed_flags (flag_key, applied_at, done_at) VALUES ('v32_unit_normalized_v1', ?, ?) ON CONFLICT(flag_key) DO NOTHING",
                (ts, ts),
            )
    except Exception as exc:
        _LOG.warning("_ensure_v32_ssot_and_kb_seeds unit normalize skipped: %s", exc)

    # 2. 幂等播种同产线不同 SKU 的真实工艺节拍差异（仅当该表为空或首次初始化标记未写入时执行）
    try:
        seeded_rates = conn.execute("SELECT 1 FROM system_seed_flags WHERE flag_key = 'v32_sku_rates_seeded'").fetchone()
        if not seeded_rates:
            lines = {
                str(r["line_code"]): float(r["net_rate"] or 60.0)
                for r in conn.execute("SELECT line_code, net_rate FROM production_lines").fetchall()
            }
            # 按食品真实工艺复杂度设定主线节拍差异（如礼盒装填慢于散装、坚果慢于软糖）
            sku_eff_factors: dict[str, float] = {
                "SKU-1001": 0.96,  # 沙琪玛 480g
                "SKU-1002": 1.05,  # 酥心糖礼盒 500g
                "SKU-1003": 0.92,  # 凤梨酥 320g
                "SKU-1004": 1.12,  # 果汁软糖 200g
                "SKU-1005": 0.94,  # 乳酸菌饮品 330ml
                "SKU-1006": 1.06,  # 冰糖雪梨 500ml
                "SKU-1007": 0.88,  # 巧克力派 6枚（夹心涂层节拍较慢）
                "SKU-1008": 1.08,  # 牛肉干 100g
                "SKU-1009": 0.86,  # 坚果礼盒 1kg（多小袋装盒节拍较慢）
                "SKU-1010": 1.04,  # 花生酥 250g
                "SKU-1011": 1.10,  # 芝麻糊 600g
                "SKU-1012": 0.89,  # 喜糖散装 5kg（大包装称重封口较慢）
                "SKU-1013": 0.91,  # 手工曲奇 150g（手工摆盘较慢）
                "SKU-1014": 0.96,  # 芒果干 120g
            }
            for s in conn.execute("SELECT sku_id, main_line FROM skus WHERE status != '停产'").fetchall():
                sid = str(s["sku_id"])
                ml = str(s["main_line"] or "")
                if not ml or ml not in lines:
                    continue
                eff = sku_eff_factors.get(sid, 1.0)
                rate = round(lines[ml] * eff, 2)
                conn.execute(
                    """
                    INSERT INTO sku_line_rates (sku_id, line_code, net_rate, eff_factor, is_primary, updated_at)
                    VALUES (?,?,?,?,1,'')
                    ON CONFLICT(sku_id, line_code) DO NOTHING
                    """,
                    (sid, ml, rate, eff),
                )
            ts = now_iso()
            conn.execute(
                "INSERT INTO system_seed_flags (flag_key, applied_at, done_at) VALUES ('v32_sku_rates_seeded', ?, ?) ON CONFLICT(flag_key) DO NOTHING",
                (ts, ts),
            )
    except Exception as exc:
        _LOG.warning("_ensure_v32_ssot_and_kb_seeds sku_line_rates skipped: %s", exc)

    # 3. 补齐企业真实业务知识库切片（避免全新库 kb_chunks 为 0 行）
    try:
        kb_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM kb_chunks").fetchone()["c"])
        if kb_cnt == 0:
            from backend.app.services import kb_engine

            seed_docs = [
                (
                    "DOC-FMCG-SOP-01",
                    "东莞智造食品_产销计划三段时界与实单冲销规范_v3.md",
                    (
                        "# 第一章 产销计划三段时界与实单冲销\n"
                        "1. 需求时界（前 7 天）：车间已领料备货，由已确认客户实单主导，严禁随意篡改预测基线。\n"
                        "2. 计划时界（第 8–21 天）：采用实单冲减预测规则（总需求 = 实单与共识预测较大值），防止重复下单。\n"
                        "3. 滚动展望期（第 22 天及以后）：由统计基线叠加季节因子与已审批商业活动驱动中长期备料。\n\n"
                        "# 第二章 食品商超允收期与效期感知净算\n"
                        "1. 商超与 KA 渠道严格执行 1/3 剩余保质期允收红线：剩余保质期不足总保质期 1/3 的成品自动标记为临期呆滞，不得计入净需求可用库存。\n"
                        "2. 净需求核算先扣减全网三仓（东莞总仓、嘉兴中转仓、天津分仓）可用现货、在途调拨与在制工单（WIP），优先通过跨仓调拨平衡区域缺口后再安排工厂补产。\n"
                    ),
                ),
                (
                    "DOC-FMCG-SOP-02",
                    "东莞智造食品_批量成型与有限产能排产作业手册_v3.md",
                    (
                        "# 第一章 批量化成型与计划订单分层\n"
                        "1. 净需求转生产订单前须经过批量规则放大：默认按整锅/整罐 50 箱倍数向上取整、不低于最小起产量 200 箱，并计入 2% 工艺损耗率。\n"
                        "2. 交期在 7 天投放窗口内的需求下达为车间正式生产工单（MO），超出投放窗口的保持为弹性计划订单，待临近投放窗再转正。\n\n"
                        "# 第二章 有限产能排产、D1-D3 硬冻结与过敏原 CIP 深洗\n"
                        "1. 前 3 天（D1–D3）为硬冻结区，已领料开工工单严禁直接删除或拖拽改排；如遇客户紧急插单，须在模拟推演沙箱试算确认影响并走变更单审批。\n"
                        "2. 含坚果、花生、乳制品及巧克力等过敏原品项切回普通品项前，强制执行 45 分钟以上 CIP 深度清洗与检测试纸复核，严防交叉污染。\n"
                        "3. 每日凌晨 02:00 执行 ERP 与 WMS 账实核对，差异超过 0.5% 自动触发熔断锁死下游派工，待数据管理员处置隔离脏数据后解锁。\n"
                    ),
                ),
            ]
            for doc_id, fname, content in seed_docs:
                kb_engine.chunk_and_index_document(conn, doc_id=doc_id, filename=fname, raw_text=content)
    except Exception as exc:
        _LOG.warning("_ensure_v32_ssot_and_kb_seeds kb_chunks skipped: %s", exc)


    # v12.5.4: 高频查询复合索引（提升大跨度聚合、排产筛选、审计回溯性能）
    v1254_indexes = [
        ("ix_sales_history_cat_wk", "sales_history", "category, week_start"),
        ("ix_forecast_baseline_ver_cat_wk", "forecast_baseline", "version, category, week_start"),
        ("ix_work_orders_fac_line_due", "work_orders", "factory_code, line_code, due_date"),
        ("ix_active_aps_fac_line_start", "active_aps_schedule", "factory_code, line_code, start_date"),
        ("ix_sales_orders_sku_due_status", "sales_orders", "sku_id, due_date, status"),
        ("ix_audit_logs_time", "audit_logs", "logged_at DESC"),
        ("ix_audit_logs_action_time", "audit_logs", "action_type, logged_at DESC"),
    ]
    for idx_name, tbl_name, cols in v1254_indexes:
        try:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl_name}({cols})")
        except Exception as exc:
            _LOG.warning("skip index %s on %s: %s", idx_name, tbl_name, exc)

    # v13.0: 企业级硬约束与执行闭环表（历史 MTTR/备件、次要资源模具/技能、半成品先序、冷库容积、4h防抖锁、WIP报工）
    try:
        from backend.app.services.aps_enterprise_constraints import ensure_v13_tables
        ensure_v13_tables(conn)
    except Exception as exc:
        _LOG.warning("ensure_v13_tables skipped: %s", exc)
