"""增量数据库迁移引擎：基于列探测幂等执行 ALTER TABLE ADD COLUMN，保障老客户数据库平滑升级。"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

_LOG = logging.getLogger(__name__)

def _is_idempotent_ddl_error(exc: Exception) -> bool:
    """区分幂等 DDL 冲突（列/索引已存在）与真实迁移失败（#052）。"""
    msg = str(exc).lower()
    return any(tok in msg for tok in ("duplicate column", "already exists", "no such table"))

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
    from backend.app.db.adapter import is_readonly_conn

    if is_readonly_conn(conn):
        return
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
        ("sop_consensus", "manual_adj_qty", "REAL NOT NULL DEFAULT 0.0"),
        ("local_users", "token_version", "INTEGER NOT NULL DEFAULT 1"),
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

    # 仅在非生产环境初始化演示角色账号，且一律使用随机盐 PBKDF2 哈希（禁止硬编码明文占位符 local-auth）
    import hashlib
    import os
    import secrets
    from backend.app.config import get_settings

    _settings = get_settings()
    if _settings.platform_env != "production":
        _seed_pw = (os.getenv("PLATFORM_DEMO_SEED_PASSWORD") or "").strip() or secrets.token_urlsafe(16)
        _has_mcp = "must_change_password" in _table_columns(conn, "local_users")
        default_users = [
            ("U-ADMIN", "admin", "张厂长（全局管理）", "管理层"),
            ("U-DATA", "data_mgr", "李敏（数据治理）", "数据管理员"),
            ("U-PLAN", "planner", "陈雪（需求计划员）", "需求计划员"),
            ("U-SCHED", "scheduler", "王磊（排程主管）", "排程主管"),
        ]
        for uid, uname, dname, role in default_users:
            existing = conn.execute("SELECT password_hash FROM local_users WHERE user_id = ?", (uid,)).fetchone()
            if not existing:
                _salt = secrets.token_hex(16)
                _digest = hashlib.pbkdf2_hmac("sha256", _seed_pw.encode("utf-8"), _salt.encode("utf-8"), 100000).hex()
                pw_hash = f"pbkdf2_sha256${_salt}${_digest}"
                if _has_mcp:
                    conn.execute(
                        "INSERT INTO local_users (user_id, username, display_name, role, password_hash, is_active, must_change_password, created_at) VALUES (?,?,?,?,?,1,1,'2026-12-09')",
                        (uid, uname, dname, role, pw_hash),
                    )
                else:
                    conn.execute(
                        "INSERT INTO local_users (user_id, username, display_name, role, password_hash, is_active, created_at) VALUES (?,?,?,?,?,1,'2026-12-09')",
                        (uid, uname, dname, role, pw_hash),
                    )
            else:
                stored_pw = str(existing["password_hash"] or "").strip()
                if not stored_pw.startswith(("pbkdf2_sha256$", "pbkdf2_v2:", "pbkdf2:")):
                    _salt = secrets.token_hex(16)
                    _digest = hashlib.pbkdf2_hmac("sha256", _seed_pw.encode("utf-8"), _salt.encode("utf-8"), 100000).hex()
                    pw_hash = f"pbkdf2_sha256${_salt}${_digest}"
                    if _has_mcp:
                        conn.execute(
                            "UPDATE local_users SET password_hash = ?, must_change_password = 1 WHERE user_id = ?",
                            (pw_hash, uid),
                        )
                    else:
                        conn.execute(
                            "UPDATE local_users SET password_hash = ? WHERE user_id = ?",
                            (pw_hash, uid),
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
    _ensure_v3_phase3_schema(conn)
    _ensure_v32_schema_and_indexes(conn)
    ensure_v15_stage1_schema(conn)
    ensure_v15_stage3_schema(conn)
    ensure_v15_2_industrial_schema(conn)
    repair_forecast_truth_tables(conn)

    # Batch 1A (T20): 幂等对齐周历 hours_per_day（以 production_lines 为准）并修正节假日/停机周可用工时
    try:
        conn.execute(
            "UPDATE line_weekly_calendar "
            "SET hours_per_day = COALESCE((SELECT pl.hours_per_day FROM production_lines pl WHERE pl.line_code = line_weekly_calendar.line_code), hours_per_day) "
            "WHERE EXISTS (SELECT 1 FROM production_lines pl WHERE pl.line_code = line_weekly_calendar.line_code AND pl.hours_per_day > 0)"
        )
        cny_sql = (
            "UPDATE line_weekly_calendar "
            "SET available_hours = ROUND(actual_workdays * hours_per_day, 2), "
            "theoretical_cap = ROUND(actual_workdays * hours_per_day * std_rate, 1), "
            "effective_cap = ROUND(actual_workdays * hours_per_day * net_rate, 1) "
            "WHERE base_workdays > 0 AND actual_workdays >= 0 AND actual_workdays < base_workdays "
            "AND ABS(available_hours - ROUND(actual_workdays * hours_per_day, 2)) > 0.01"
        )
        cur_cny = conn.execute(cny_sql)
        if getattr(cur_cny, "rowcount", 0) and cur_cny.rowcount > 0:
            applied.append(f"line_weekly_calendar.cny_hours_fixed:{cur_cny.rowcount}")
    except Exception as exc:
        _LOG.debug("cny calendar hours migration skipped: %s", exc)

    # Batch 2 / Wave 2A: 幂等确保后半段执行闭环表存在
    try:
        from backend.app.services import execution_loop as _exec_loop
        _exec_loop.ensure_wave2a_schema(conn)
    except Exception as exc:
        _LOG.debug("wave2a schema migration skipped: %s", exc)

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

    from backend.app.db.adapter import get_dialect
    from backend.app.db.tenant_context import get_current_tenant

    tenant = get_current_tenant() or "default"
    # Batch 2 / Wave 2A: 幂等确保后半段执行闭环表存在
    try:
        from backend.app.services import execution_loop as _exec_loop
        _exec_loop.ensure_wave2a_schema(conn)
    except Exception as exc:
        _LOG.debug("wave2a schema migration skipped: %s", exc)

    if get_dialect(conn) == "sqlite":
        try:
            row = conn.execute("PRAGMA database_list").fetchone()
            if row and row[2]:
                return f"sqlite:{row[2]}:{tenant}"
        except Exception as _exc:
            _LOG.debug("PRAGMA database_list fallback in _mig_db_key: %s", _exc)
    base = os.environ.get("DATABASE_URL") or os.environ.get("PLATFORM_DB_PATH") or str(id(conn))
    return f"{base}:{tenant}"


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
    ensure_v15_3_process_routing_schema(conn)
    _V15_2_ENSURED_DBS.add(db_key)


def ensure_v15_3_process_routing_schema(conn: Any) -> None:
    """Wave P1 幂等迁移：skus.primary_process_code 与 routing_operations.process_code 补列及零漂移回填。"""
    sku_cols = _table_columns(conn, "skus")
    if sku_cols and "primary_process_code" not in sku_cols:
        try:
            conn.execute("ALTER TABLE skus ADD COLUMN primary_process_code TEXT NOT NULL DEFAULT ''")
        except Exception as exc:
            _LOG.warning("ensure_v15_3 add skus.primary_process_code skipped: %s", exc)
        sku_cols = _table_columns(conn, "skus")
    ro_cols = _table_columns(conn, "routing_operations")
    if ro_cols and "process_code" not in ro_cols:
        try:
            conn.execute("ALTER TABLE routing_operations ADD COLUMN process_code TEXT NOT NULL DEFAULT ''")
        except Exception as exc:
            _LOG.warning("ensure_v15_3 add routing_operations.process_code skipped: %s", exc)
        ro_cols = _table_columns(conn, "routing_operations")

    has_slr = bool(_table_columns(conn, "sku_line_rates"))
    has_plc = bool(_table_columns(conn, "process_line_compat"))
    if sku_cols and "primary_process_code" in sku_cols and (has_slr or has_plc):
        try:
            need_skus = conn.execute(
                "SELECT sku_id, COALESCE(main_line, '') AS main_line FROM skus WHERE COALESCE(primary_process_code, '') = ''"
            ).fetchall()
            for r in need_skus:
                sid, ml = str(r["sku_id"]), str(r["main_line"] or "")
                pcode = ""
                if has_slr:
                    sr = conn.execute(
                        "SELECT process_code FROM sku_line_rates WHERE sku_id = ? AND COALESCE(is_enabled, 1) = 1 AND COALESCE(process_code, '') != '' ORDER BY COALESCE(is_primary, 0) DESC, line_code ASC LIMIT 1",
                        (sid,),
                    ).fetchone()
                    pcode = str(sr["process_code"]) if sr else ""
                if not pcode and has_plc and ml:
                    pr = conn.execute(
                        "SELECT process_code FROM process_line_compat WHERE line_code = ? AND COALESCE(is_enabled, 1) = 1 ORDER BY COALESCE(priority, 99) ASC, process_code ASC LIMIT 1",
                        (ml,),
                    ).fetchone()
                    pcode = str(pr["process_code"]) if pr else ""
                if pcode:
                    conn.execute("UPDATE skus SET primary_process_code = ? WHERE sku_id = ? AND COALESCE(primary_process_code, '') = ''", (pcode, sid))
        except Exception as exc:
            _LOG.warning("ensure_v15_3 backfill skus.primary_process_code skipped: %s", exc)

    if ro_cols and "process_code" in ro_cols and (has_slr or has_plc):
        try:
            need_ros = conn.execute(
                "SELECT id, sku_id, COALESCE(line_code, '') AS line_code FROM routing_operations WHERE COALESCE(process_code, '') = ''"
            ).fetchall()
            for r in need_ros:
                oid, sid, lc = int(r["id"]), str(r["sku_id"]), str(r["line_code"] or "")
                pcode = ""
                if has_slr and lc:
                    sr = conn.execute(
                        "SELECT process_code FROM sku_line_rates WHERE sku_id = ? AND line_code = ? AND COALESCE(process_code, '') != '' LIMIT 1",
                        (sid, lc),
                    ).fetchone()
                    pcode = str(sr["process_code"]) if sr else ""
                if not pcode and has_plc and lc:
                    pr = conn.execute(
                        "SELECT process_code FROM process_line_compat WHERE line_code = ? AND COALESCE(is_enabled, 1) = 1 ORDER BY COALESCE(priority, 99) ASC, process_code ASC LIMIT 1",
                        (lc,),
                    ).fetchone()
                    pcode = str(pr["process_code"]) if pr else ""
                if pcode:
                    conn.execute("UPDATE routing_operations SET process_code = ? WHERE id = ? AND COALESCE(process_code, '') = ''", (pcode, oid))
        except Exception as exc:
            _LOG.warning("ensure_v15_3 backfill routing_operations.process_code skipped: %s", exc)
    ensure_v15_4_fulfillment_archetype_schema(conn)


def ensure_v15_4_fulfillment_archetype_schema(conn: Any) -> None:
    """Wave P2 幂等迁移：MTS/MTO/ATO/ETO 履约原型、解耦点、联副产品 BOM 与替代/委外路由（零漂移默认值）。"""
    sku_cols = _table_columns(conn, "skus")
    if sku_cols:
        for col, col_def in (
            ("fulfillment_mode", "TEXT NOT NULL DEFAULT 'MTS'"),
            ("is_decoupling_point", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col not in sku_cols:
                try:
                    conn.execute(f"ALTER TABLE skus ADD COLUMN {col} {col_def}")
                except Exception as exc:
                    _LOG.warning("ensure_v15_4 add skus.%s skipped: %s", col, exc)
    ro_cols = _table_columns(conn, "routing_operations")
    if ro_cols:
        for col, col_def in (
            ("routing_group_id", "TEXT NOT NULL DEFAULT 'PRIMARY'"),
            ("is_subcontract", "INTEGER NOT NULL DEFAULT 0"),
            ("vendor_code", "TEXT NOT NULL DEFAULT ''"),
            ("subcontract_lead_days", "INTEGER NOT NULL DEFAULT 0"),
            ("unit_subcontract_fee", "REAL NOT NULL DEFAULT 0.0"),
        ):
            if col not in ro_cols:
                try:
                    conn.execute(f"ALTER TABLE routing_operations ADD COLUMN {col} {col_def}")
                except Exception as exc:
                    _LOG.warning("ensure_v15_4 add routing_operations.%s skipped: %s", col, exc)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bom_outputs (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                parent_sku_id    TEXT NOT NULL,
                output_sku_id    TEXT NOT NULL,
                output_type      TEXT NOT NULL DEFAULT 'co_product',
                yield_ratio      REAL NOT NULL DEFAULT 0.1,
                cost_alloc_ratio REAL NOT NULL DEFAULT 0.0,
                notes            TEXT NOT NULL DEFAULT '',
                updated_at       TEXT NOT NULL DEFAULT '',
                UNIQUE(parent_sku_id, output_sku_id)
            )
            """
        )
    except Exception as exc:
        _LOG.warning("ensure_v15_4 create bom_outputs skipped: %s", exc)
    ensure_v15_5_platform_extensibility_schema(conn)


def ensure_v15_5_platform_extensibility_schema(conn: Any) -> None:
    """Wave P3 幂等迁移：UDF 自定义属性、通用属性换线矩阵、条件作用域规则、双模滚动客户预测。"""
    ddls = (
        """
        CREATE TABLE IF NOT EXISTS entity_custom_attributes (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type       TEXT NOT NULL,
            attr_key          TEXT NOT NULL,
            attr_label        TEXT NOT NULL,
            data_type         TEXT NOT NULL DEFAULT 'text',
            enum_options_json TEXT NOT NULL DEFAULT '[]',
            is_changeover_dim INTEGER NOT NULL DEFAULT 0,
            show_in_table     INTEGER NOT NULL DEFAULT 1,
            default_val       TEXT NOT NULL DEFAULT '',
            updated_at        TEXT NOT NULL DEFAULT '',
            UNIQUE(entity_type, attr_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS custom_attribute_values (
            entity_type TEXT NOT NULL,
            entity_id   TEXT NOT NULL,
            attr_key    TEXT NOT NULL,
            attr_value  TEXT NOT NULL DEFAULT '',
            updated_at  TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (entity_type, entity_id, attr_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS attr_changeover_rules (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            attr_key       TEXT NOT NULL,
            from_val       TEXT NOT NULL,
            to_val         TEXT NOT NULL,
            changeover_min REAL NOT NULL DEFAULT 15.0,
            requires_clean INTEGER NOT NULL DEFAULT 0,
            notes          TEXT NOT NULL DEFAULT '',
            updated_at     TEXT NOT NULL DEFAULT '',
            UNIQUE(attr_key, from_val, to_val)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS scoped_policy_rules (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            rule_key    TEXT NOT NULL,
            scope_json  TEXT NOT NULL DEFAULT '{}',
            value_json  TEXT NOT NULL DEFAULT 'null',
            priority    INTEGER NOT NULL DEFAULT 10,
            is_enabled  INTEGER NOT NULL DEFAULT 1,
            description TEXT NOT NULL DEFAULT '',
            updated_at  TEXT NOT NULL DEFAULT ''
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS rolling_customer_forecasts (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            customer          TEXT NOT NULL,
            sku_id            TEXT NOT NULL,
            week_start        TEXT NOT NULL,
            raw_forecast_qty  REAL NOT NULL DEFAULT 0.0,
            realization_ratio REAL NOT NULL DEFAULT 1.0,
            debiased_qty      REAL NOT NULL DEFAULT 0.0,
            notes             TEXT NOT NULL DEFAULT '',
            updated_at        TEXT NOT NULL DEFAULT '',
            UNIQUE(customer, sku_id, week_start)
        )
        """,
    )
    for sql in ddls:
        try:
            conn.execute(sql)
        except Exception as exc:
            _LOG.warning("ensure_v15_5 DDL skipped: %s", exc)
    ensure_v15_6_wave_p4_schema(conn)
    ensure_v16_wave2b_collab_schema(conn)
    ensure_v16_wave2c_review_schema(conn)
    ensure_v16_wave4a_modeling_schema(conn)
    ensure_v16_wave4b_supply_chain_schema(conn)
    ensure_v16_wave4c_enterprise_ext_schema(conn)


def ensure_v16_wave2c_review_schema(conn: Any) -> None:
    """Wave 2C 幂等迁移：周期复盘 KPI 历史快照表与老板汇报限期只读分享链接表。"""
    from backend.app.db.adapter import is_readonly_conn

    if is_readonly_conn(conn):
        return
    ddls = (
        """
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
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS executive_share_links (
            token TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            factory_code TEXT NOT NULL DEFAULT 'all',
            payload_json TEXT NOT NULL DEFAULT '{}',
            expires_at TEXT NOT NULL,
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT ''
        )
        """,
    )
    for sql in ddls:
        try:
            conn.execute(sql)
        except Exception as exc:
            _LOG.warning("ensure_v16_wave2c DDL skipped: %s", exc)


def ensure_v16_wave2b_collab_schema(conn: Any) -> None:
    """Wave 2B 幂等迁移：按人通知状态、个人待办SLA、对象评论@留痕、计划变更通知回执及五角色演示账号。"""
    from backend.app.db.adapter import is_readonly_conn

    if is_readonly_conn(conn):
        return
    try:
        cols = _table_columns(conn, "local_users")
        if cols and "factory_scope" not in cols:
            conn.execute("ALTER TABLE local_users ADD COLUMN factory_scope TEXT NOT NULL DEFAULT 'all'")
    except Exception as exc:
        _LOG.debug("ensure_v16 factory_scope alter skipped: %s", exc)
    ddls = (
        """
        CREATE TABLE IF NOT EXISTS user_notification_states (
            user_id TEXT NOT NULL,
            notif_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'unread',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (user_id, notif_key)
        )
        """,
        """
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
        )
        """,
        """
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
        )
        """,
        """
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
        )
        """,
    )
    for sql in ddls:
        try:
            conn.execute(sql)
        except Exception as exc:
            _LOG.warning("ensure_v16 DDL skipped: %s", exc)
    # 若存在演示 admin 账号，幂等补齐 A14 缺失的 5 个岗位演示账号（空白库绝不写入）
    try:
        has_admin = conn.execute("SELECT 1 FROM local_users WHERE username = 'admin' LIMIT 1").fetchone()
        if has_admin is not None:
            from backend.app.db.adapter import now_iso as _now_iso
            from backend.app.db.security import hash_password

            extra_users = (
                ("U-SALES", "sales", "陈销售", "销售专员"),
                ("U-BUYER", "buyer", "林采购", "采购专员"),
                ("U-WH", "warehouse", "周仓管", "仓库管理员"),
                ("U-FOREMAN", "foreman", "赵班长", "车间班长"),
                ("U-BOSS-RO", "boss_ro", "李高管(只读)", "高管只读"),
            )
            ts = _now_iso()
            has_must_change = "must_change_password" in _table_columns(conn, "local_users")
            has_scope = "factory_scope" in _table_columns(conn, "local_users")
            for uid, uname, dname, role in extra_users:
                if conn.execute("SELECT 1 FROM local_users WHERE username = ?", (uname,)).fetchone():
                    continue
                pw_hash = hash_password("123456")
                if has_must_change and has_scope:
                    conn.execute(
                        "INSERT INTO local_users (user_id, username, display_name, role, password_hash, is_active, must_change_password, factory_scope, created_at) VALUES (?,?,?,?,?,1,0,'all',?)",
                        (uid, uname, dname, role, pw_hash, ts),
                    )
                else:
                    conn.execute(
                        "INSERT INTO local_users (user_id, username, display_name, role, password_hash, is_active, created_at) VALUES (?,?,?,?,?,1,?)",
                        (uid, uname, dname, role, pw_hash, ts),
                    )
    except Exception as exc:
        _LOG.debug("ensure_v16 extra role users seed skipped: %s", exc)


def ensure_v15_6_wave_p4_schema(conn: Any) -> None:
    """Wave P4 幂等迁移：多租户注册表与动态多维计划层级节点表。"""
    from backend.app.db.adapter import is_readonly_conn

    if is_readonly_conn(conn):
        return
    ddls = (
        """
        CREATE TABLE IF NOT EXISTS tenants_registry (
            tenant_slug      TEXT PRIMARY KEY,
            display_name     TEXT NOT NULL,
            industry_pack_id TEXT NOT NULL DEFAULT 'discrete_mfg',
            tenant_type      TEXT NOT NULL DEFAULT 'production',
            parent_tenant    TEXT NOT NULL DEFAULT '',
            status           TEXT NOT NULL DEFAULT 'active',
            created_by       TEXT NOT NULL DEFAULT '系统',
            created_at       TEXT NOT NULL DEFAULT '',
            updated_at       TEXT NOT NULL DEFAULT ''
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS hierarchy_nodes (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            dim        TEXT NOT NULL,
            node_id    TEXT NOT NULL,
            node_name  TEXT NOT NULL,
            parent_id  TEXT NOT NULL DEFAULT '',
            level      INTEGER NOT NULL DEFAULT 1,
            weight     REAL NOT NULL DEFAULT 1.0,
            attrs_json TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL DEFAULT '',
            UNIQUE(dim, node_id)
        )
        """,
    )
    for sql in ddls:
        try:
            conn.execute(sql)
        except Exception as exc:
            _LOG.warning("ensure_v15_6 DDL skipped: %s", exc)


def repair_forecast_truth_tables(conn: Any) -> None:
    """Pillar 7 幂等数据真值修复（空库与只读连接 100% 安全）：
    1) 修复 sku_model_selection 历史矛盾 FVA（无实绩重叠置 NULL，有重叠严格满足 fva = wape_baseline - wape_with_events）；
    2) 同步 model_pool 胜出计数、真实平均回测误差与选中状态；
    3) 清理 factor_pool 冲突的旧天气行，并将供应侧「产能约束」从需求因子白名单排除；
    4) 一次性升级默认 promo_cannibalization_pct=12.0 与 op_alt_line_routing=1（后续尊重人工修改）。
    """
    from backend.app.db.cache import is_readonly_conn

    if is_readonly_conn(conn):
        return
    try:
        # 1) sku_model_selection FVA 算术一致化（纯 SQL 实现，避免 L1→L3 反向导入）
        if _table_columns(conn, "sku_model_selection"):
            mismatches = conn.execute(
                """
                SELECT sku_id, wape_baseline, wape_with_events, fva
                FROM sku_model_selection
                WHERE wape_with_events IS NOT NULL
                  AND ABS(COALESCE(fva, 0.0) - (COALESCE(wape_baseline, 0.0) - wape_with_events)) > 0.15
                """
            ).fetchall()
            if mismatches:
                ent_row = (
                    conn.execute("SELECT active_version FROM enterprise_config WHERE id = 1").fetchone()
                    if _table_columns(conn, "enterprise_config")
                    else None
                )
                active_ver = str(ent_row["active_version"] or "") if ent_row else ""
                has_ev_tables = _table_columns(conn, "forecast_baseline") and _table_columns(conn, "sales_history") and _table_columns(conn, "event_weekly_impacts")
                for row in mismatches:
                    sid = str(row["sku_id"])
                    ov_rows = (
                        conn.execute(
                            """
                            SELECT fb.baseline_qty,
                                   SUM(sh.actual_qty) AS actual_qty,
                                   COALESCE((
                                       SELECT SUM(ewi.delta_qty)
                                       FROM event_weekly_impacts ewi
                                       WHERE ewi.sku_id = fb.sku_id AND ewi.week_start = fb.week_start AND ewi.status = '已采纳'
                                   ), 0.0) AS ev_delta
                            FROM forecast_baseline fb
                            JOIN sales_history sh
                              ON sh.sku_id = fb.sku_id AND sh.week_start = fb.week_start
                             AND sh.is_duplicate = '否' AND sh.actual_qty IS NOT NULL AND sh.actual_qty >= 0
                            WHERE fb.sku_id = ? AND fb.version = ?
                            GROUP BY fb.version, fb.sku_id, fb.week_start, fb.baseline_qty
                            """,
                            (sid, active_ver),
                        ).fetchall()
                        if (has_ev_tables and active_ver)
                        else []
                    )
                    has_ev_ov = any(abs(float(r["ev_delta"] or 0.0)) > 1e-6 for r in ov_rows)
                    if not ov_rows or not has_ev_ov:
                        conn.execute(
                            "UPDATE sku_model_selection SET wape_with_events = NULL, fva = NULL, bias_with_events = NULL WHERE sku_id = ?",
                            (sid,),
                        )
                    else:
                        act_sum = sum(abs(float(r["actual_qty"] or 0.0)) for r in ov_rows)
                        if act_sum < 1e-6:
                            conn.execute(
                                "UPDATE sku_model_selection SET wape_with_events = NULL, fva = NULL, bias_with_events = NULL WHERE sku_id = ?",
                                (sid,),
                            )
                        else:
                            ev_err = sum(abs(max(0.0, float(r["baseline_qty"] or 0.0) + float(r["ev_delta"] or 0.0)) - float(r["actual_qty"] or 0.0)) for r in ov_rows)
                            ev_bias = sum(max(0.0, float(r["baseline_qty"] or 0.0) + float(r["ev_delta"] or 0.0)) - float(r["actual_qty"] or 0.0) for r in ov_rows)
                            w_ev = round(ev_err / act_sum * 100.0, 1)
                            b_ev = round(ev_bias / act_sum * 100.0, 1)
                            w_base = float(row["wape_baseline"] or 0.0)
                            conn.execute(
                                "UPDATE sku_model_selection SET wape_with_events = ?, fva = ?, bias_with_events = ? WHERE sku_id = ?",
                                (w_ev, round(w_base - w_ev, 1), b_ev, sid),
                            )

        # 2) model_pool 同步真实胜出 SKU 构成（纯 SQL 实现，避免 L1→L3 反向导入）
        if _table_columns(conn, "model_pool") and _table_columns(conn, "sku_model_selection") and _table_columns(conn, "skus"):
            win_rows = conn.execute(
                """
                SELECT m.selected_model,
                       COUNT(*) AS win_count,
                       AVG(CASE WHEN m.wape_baseline IS NOT NULL AND m.wape_baseline > 0 THEN m.wape_baseline END) AS avg_wape,
                       AVG(CASE WHEN m.mae IS NOT NULL AND m.mae > 0 THEN m.mae END) AS avg_mae
                FROM sku_model_selection m
                JOIN skus s ON s.sku_id = m.sku_id
                WHERE COALESCE(s.status, '在售') != '停产'
                  AND COALESCE(m.selected_model, '') != ''
                GROUP BY m.selected_model
                ORDER BY win_count DESC, avg_wape ASC
                """
            ).fetchall()
            tot_w = sum(int(r["win_count"] or 0) for r in win_rows)
            if tot_w > 0:
                pool_names = {str(r["model_name"]) for r in conn.execute("SELECT model_name FROM model_pool").fetchall()}
                winners_seen: set[str] = set()
                for rank, wr in enumerate(win_rows):
                    mname = str(wr["selected_model"])
                    wc = int(wr["win_count"] or 0)
                    pct = round(wc / tot_w * 100.0, 1)
                    st = "选中" if rank == 0 else "候选"
                    note = f"当前胜出 {wc} 个 SKU（占比 {pct:.1f}%）"
                    winners_seen.add(mname)
                    if mname in pool_names:
                        conn.execute(
                            """
                            UPDATE model_pool
                            SET status = ?,
                                backtest_wape = COALESCE(?, backtest_wape),
                                backtest_mae = COALESCE(?, backtest_mae),
                                notes = ?
                            WHERE model_name = ?
                            """,
                            (
                                st,
                                round(float(wr["avg_wape"]), 1) if wr["avg_wape"] is not None else None,
                                round(float(wr["avg_mae"]), 1) if wr["avg_mae"] is not None else None,
                                note,
                                mname,
                            ),
                        )
                for mname in pool_names - winners_seen:
                    cur_r = conn.execute("SELECT status FROM model_pool WHERE model_name = ?", (mname,)).fetchone()
                    if cur_r and str(cur_r["status"] or "") in ("选中", "超时降级"):
                        conn.execute(
                            "UPDATE model_pool SET status = '备选', notes = '本批暂无胜出 SKU' WHERE model_name = ?",
                            (mname,),
                        )

        # 3) factor_pool 冲突清理与供应侧约束隔离
        if _table_columns(conn, "factor_pool"):
            has_live_wx = conn.execute(
                "SELECT 1 FROM factor_pool WHERE factor_name = '实时天气修正' AND is_whitelisted = 1"
            ).fetchone()
            if has_live_wx:
                conn.execute("DELETE FROM factor_pool WHERE factor_name = '天气' AND is_whitelisted = 0")
            cap_row = conn.execute(
                "SELECT is_whitelisted FROM factor_pool WHERE factor_name = '产能约束'"
            ).fetchone()
            if cap_row and int(cap_row["is_whitelisted"] or 0) == 1:
                conn.execute(
                    """
                    UPDATE factor_pool
                    SET is_whitelisted = 0, verdict = '排除(供应约束)',
                        notes = '产能属于供应侧约束，严禁混入无约束需求预测因子池'
                    WHERE factor_name = '产能约束'
                    """
                )
            if _table_columns(conn, "factor_contributions"):
                conn.execute("DELETE FROM factor_contributions WHERE factor_name = '产能约束'")

        # 4) 一次性策略默认升级（后续尊重用户人工调整，绝不覆写）
        if _table_columns(conn, "system_kv"):
            import json as _json

            if not conn.execute("SELECT 1 FROM system_kv WHERE k = 'meta:pillar7_policy_v1'").fetchone():
                pp_cols = _table_columns(conn, "planning_policies")
                if "policy_json" in pp_cols:
                    cur_pol = conn.execute(
                        "SELECT policy_json FROM planning_policies WHERE id = 1"
                    ).fetchone()
                    if cur_pol and cur_pol["policy_json"]:
                        try:
                            p_obj = _json.loads(str(cur_pol["policy_json"]))
                            if isinstance(p_obj, dict) and abs(float(p_obj.get("promo_cannibalization_pct") or 0.0)) < 1e-6:
                                p_obj["promo_cannibalization_pct"] = 12.0
                                conn.execute(
                                    "UPDATE planning_policies SET policy_json = ? WHERE id = 1",
                                    (_json.dumps(p_obj, ensure_ascii=False),),
                                )
                        except Exception as _exc:
                            _LOG.debug("ignored non-fatal error in db/migrations.py:722: %s", _exc)
                conn.execute(
                    "INSERT INTO system_kv (k, val) VALUES ('meta:pillar7_policy_v1', '1') ON CONFLICT(k) DO NOTHING"
                )
            if not conn.execute("SELECT 1 FROM system_kv WHERE k = 'meta:pillar7_aps_alt_v1'").fetchone():
                if _table_columns(conn, "aps_orchestration_operators"):
                    conn.execute(
                        "UPDATE aps_orchestration_operators SET is_enabled = 1 WHERE op_id = 'op_alt_line_routing'"
                    )
                conn.execute(
                    "INSERT INTO system_kv (k, val) VALUES ('meta:pillar7_aps_alt_v1', '1') ON CONFLICT(k) DO NOTHING"
                )
            # Pillar 8.1: 清除历史上没有真实出库实绩重叠却硬编码的虚假 FVA（如 54 条固定 +3.60 pp）
            if not conn.execute("SELECT 1 FROM system_kv WHERE k = 'meta:pillar8_fva_truth_v1'").fetchone():
                if _table_columns(conn, "sku_model_selection"):
                    sel_rows8 = conn.execute(
                        "SELECT sku_id, wape_baseline, wape_with_events FROM sku_model_selection WHERE wape_with_events IS NOT NULL"
                    ).fetchall()
                    tot_sel8 = conn.execute("SELECT COUNT(*) FROM sku_model_selection").fetchone()[0]
                    if tot_sel8 > 0:
                        ent_r8 = (
                            conn.execute("SELECT active_version FROM enterprise_config WHERE id = 1").fetchone()
                            if _table_columns(conn, "enterprise_config")
                            else None
                        )
                        ver8 = str(ent_r8["active_version"] or "") if ent_r8 else ""
                        has_ev_t8 = (
                            _table_columns(conn, "forecast_baseline")
                            and _table_columns(conn, "sales_history")
                            and _table_columns(conn, "event_weekly_impacts")
                        )
                        for sr8 in sel_rows8:
                            sid8 = str(sr8["sku_id"])
                            ov8 = (
                                conn.execute(
                                    """
                                    SELECT fb.baseline_qty,
                                           SUM(sh.actual_qty) AS actual_qty,
                                           COALESCE((
                                               SELECT SUM(ewi.delta_qty)
                                               FROM event_weekly_impacts ewi
                                               WHERE ewi.sku_id = fb.sku_id AND ewi.week_start = fb.week_start AND ewi.status = '已采纳'
                                           ), 0.0) AS ev_delta
                                    FROM forecast_baseline fb
                                    JOIN sales_history sh
                                      ON sh.sku_id = fb.sku_id AND sh.week_start = fb.week_start
                                     AND sh.is_duplicate = '否' AND sh.actual_qty IS NOT NULL AND sh.actual_qty >= 0
                                    WHERE fb.sku_id = ? AND fb.version = ?
                                    GROUP BY fb.version, fb.sku_id, fb.week_start, fb.baseline_qty
                                    """,
                                    (sid8, ver8),
                                ).fetchall()
                                if (has_ev_t8 and ver8)
                                else []
                            )
                            if not ov8 or not any(abs(float(x["ev_delta"] or 0.0)) > 1e-6 for x in ov8):
                                conn.execute(
                                    "UPDATE sku_model_selection SET wape_with_events = NULL, fva = NULL, bias_with_events = NULL WHERE sku_id = ?",
                                    (sid8,),
                                )
                        conn.execute(
                            "INSERT INTO system_kv (k, val) VALUES ('meta:pillar8_fva_truth_v1', '1') ON CONFLICT(k) DO NOTHING"
                        )
            # Pillar 8.2: 若 factor_pool 实时天气修正已入白名单，一次性对齐 planning_feature_registry 开关
            if not conn.execute("SELECT 1 FROM system_kv WHERE k = 'meta:pillar8_wx_flag_v1'").fetchone():
                if _table_columns(conn, "planning_feature_registry") and _table_columns(conn, "factor_pool"):
                    has_wx_wl = conn.execute(
                        "SELECT 1 FROM factor_pool WHERE factor_name = '实时天气修正' AND is_whitelisted = 1"
                    ).fetchone()
                    if has_wx_wl:
                        conn.execute(
                            """
                            INSERT INTO planning_feature_registry (feature_key, enabled, mode, params_json, updated_by, updated_at)
                            VALUES ('evt_weather_signal', 1, 'active', '{}', 'pillar8', '')
                            ON CONFLICT(feature_key) DO UPDATE SET enabled = 1, mode = 'active'
                            """
                        )
                        conn.execute(
                            "INSERT INTO system_kv (k, val) VALUES ('meta:pillar8_wx_flag_v1', '1') ON CONFLICT(k) DO NOTHING"
                        )
            # Pillar 8.3: 一次性默认开启在途物料 ETA 动态齐套时间窗（严格校验 eta <= due_date，后续尊重人工关闭）
            if not conn.execute("SELECT 1 FROM system_kv WHERE k = 'meta:pillar8_atp_v1'").fetchone():
                if _table_columns(conn, "aps_orchestration_operators"):
                    has_atp_op = conn.execute(
                        "SELECT 1 FROM aps_orchestration_operators WHERE op_id = 'op_dynamic_atp_window'"
                    ).fetchone()
                    if has_atp_op:
                        conn.execute(
                            "UPDATE aps_orchestration_operators SET is_enabled = 1 WHERE op_id = 'op_dynamic_atp_window'"
                        )
                        conn.execute(
                            "INSERT INTO system_kv (k, val) VALUES ('meta:pillar8_atp_v1', '1') ON CONFLICT(k) DO NOTHING"
                        )
    except Exception as exc:
        _LOG.warning("repair_forecast_truth_tables skipped: %s", exc)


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
            WHERE unit_price > 0 AND unit_cost > 0 AND (gross_margin IS NULL OR gross_margin <= 0)
            """
        )
        conn.execute(
            """
            UPDATE skus
            SET pallet_qty = CASE WHEN category LIKE '%礼盒%' THEN 40 ELSE 50 END
            WHERE pallet_qty IS NULL OR pallet_qty <= 0
            """
        )

    # 清理历史上两对结构与数据完全重复的冗余表（#030：先校验行数，仅 0 行空表允许 DROP，非空表保留并告警）
    from backend.app.db.adapter import table_exists as _tbl_exists

    for _legacy_tbl in ("warehouse_inventory", "alternate_bom"):
        try:
            if not _tbl_exists(conn, _legacy_tbl):
                continue
            _cnt_row = conn.execute(f"SELECT COUNT(*) FROM {_legacy_tbl}").fetchone()
            _cnt = int(_cnt_row[0] or 0) if _cnt_row is not None else 0
            if _cnt == 0:
                conn.execute(f"DROP TABLE IF EXISTS {_legacy_tbl}")
            else:
                _LOG.warning("skip dropping legacy table %s because it still contains %d rows", _legacy_tbl, _cnt)
        except Exception as exc:
            _LOG.warning("safe drop legacy table %s skipped: %s", _legacy_tbl, exc)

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


def _ensure_v32_schema_and_indexes(conn: Any) -> None:
    """V3.2 纯 DDL 迁移：仅创建 system_seed_flags 标记表与高频复合索引，严禁导入业务服务或写入演示数据。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS system_seed_flags (
            flag_key TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT '',
            done_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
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
        )
        """
    )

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


def ensure_v16_wave4a_modeling_schema(conn: Any) -> None:
    """Wave 4A (M1/M2/M5/M6/M7/M13/M14) 核心制造建模表与列幂等迁移。"""
    alter_specs = [
        ("skus", "item_type", "TEXT DEFAULT 'FG'"),
        ("skus", "family_id", "TEXT DEFAULT ''"),
        ("skus", "family_name", "TEXT DEFAULT ''"),
        ("skus", "flavor_attr", "TEXT DEFAULT ''"),
        ("skus", "pack_spec", "TEXT DEFAULT ''"),
        ("skus", "allergen_tag", "TEXT DEFAULT '无过敏原'"),
        ("skus", "parent_recipe_id", "TEXT DEFAULT ''"),
        ("skus", "moq_qty", "REAL DEFAULT 100"),
        ("skus", "order_multiple_qty", "REAL DEFAULT 10"),
        ("production_lines", "oee_availability", "REAL DEFAULT 0.88"),
        ("production_lines", "oee_performance", "REAL DEFAULT 0.92"),
        ("production_lines", "oee_quality", "REAL DEFAULT 0.985"),
        ("sku_changeover_matrix", "changeover_type", "TEXT DEFAULT 'inter_family'"),
        ("sku_changeover_matrix", "allergen_from_rank", "INTEGER DEFAULT 0"),
        ("sku_changeover_matrix", "allergen_to_rank", "INTEGER DEFAULT 0"),
        ("sku_changeover_matrix", "cip_station_id", "TEXT DEFAULT ''"),
        ("bom_items", "bom_version", "TEXT DEFAULT 'V1.0'"),
        ("bom_items", "effective_from", "TEXT DEFAULT '2026-01-01'"),
        ("bom_items", "effective_to", "TEXT DEFAULT '2099-12-31'"),
        ("work_orders", "bom_version_locked", "TEXT DEFAULT 'V1.0'"),
    ]
    for tbl, col, col_def in alter_specs:
        if col not in _table_columns(conn, tbl):
            try:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {col_def}")
            except Exception as exc:
                if not _is_idempotent_ddl_error(exc):
                    _LOG.warning("wave4a alter %s.%s failed: %s", tbl, col, exc)

    for ddl in (
        """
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
        )
        """,
        """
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
        )
        """,
        """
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
        )
        """,
        """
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
        )
        """,
        """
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
        )
        """,
        """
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
        )
        """,
        """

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
        """,
    ):
        conn.execute(ddl)

def ensure_v16_wave4b_supply_chain_schema(conn: Any) -> None:
    """Wave 4B (M3/M4/M8/M9/M10/M11/M15/M16/M17) 幂等建表。"""
    from backend.app.db.adapter import is_readonly_conn

    if is_readonly_conn(conn):
        return
    for ddl in (
        """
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
        """,
        """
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
        """,
        """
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
        """,
        """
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
        """,
        """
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
        """,
        """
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
        """,
        """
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
        """,
        """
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
        """,
        """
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
        """,
    ):
        conn.execute(ddl)

def ensure_v16_wave4c_enterprise_ext_schema(conn: Any) -> None:
    """Wave 4C (M18/M19/M22/M23/M24/M25) 幂等建表。"""
    from backend.app.db.adapter import is_readonly_conn

    if is_readonly_conn(conn):
        return
    for ddl in (
        """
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
        """,
        """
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
        """,
        """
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
        """,
        """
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
        """,
        """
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
        """,
        """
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
        """,
    ):
        conn.execute(ddl)
