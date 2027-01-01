"""SCM v2 控制面/字典/经验库 Schema 保障（与 infra/postgres/pg_v2_control_plane_ddl.sql 列契约一致）。"""
from __future__ import annotations

import json
import logging
from typing import Any

from backend.app.db.adapter import get_dialect

_LOG = logging.getLogger(__name__)

CONTROL_PLANE_DOMAINS = ("LINES", "SHIFTS_CALENDAR", "CONSTRAINTS_5M1E", "PLANNING_MODE")
DICTIONARY_CATEGORIES = ("TERM", "KPI", "FORMULA", "RULE_PARAM")
RULE_STRENGTHS = ("SOFT", "HARD")


def ensure_v2_control_plane_schema(conn: Any) -> None:
    """幂等建表：当前连接 schema 下的 3 张 P1 控制面核心表（不修改冻结 DDL 文件）。

    高频只读接口也会调用本函数：表已齐全时直接查元数据快速返回，避免每次请求执行
    CREATE TABLE IF NOT EXISTS 触发 SQLite 写锁/DDL 锁竞争（导致并发写请求 database is locked）。
    """
    pg = get_dialect(conn) == "postgresql"
    tables = ("cfg_control_plane_versions", "cfg_business_dictionary", "ai_experience_rules")
    try:
        if pg:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM information_schema.tables "
                "WHERE table_schema = current_schema() AND table_name IN (?, ?, ?)",
                tables,
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM sqlite_master WHERE type = 'table' "
                "AND name IN (?, ?, ?)",
                tables,
            ).fetchone()
        if row is not None and int(row[0] if not isinstance(row, dict) else row["c"]) == 3:
            return
    except Exception as exc:
        # 元数据查询异常（如只读/特殊 schema）时仍走下方幂等建表，由数据库裁决
        _LOG.debug("v2 control-plane schema metadata probe failed: %s", exc)
    id_col = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    json_type = "JSONB" if pg else "TEXT"
    ts_type = "TIMESTAMPTZ" if pg else "TEXT"
    now_default = "DEFAULT NOW()" if pg else "DEFAULT ''"

    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS cfg_control_plane_versions (
            id {id_col},
            tenant_id TEXT NOT NULL,
            config_domain TEXT NOT NULL CHECK (config_domain IN ('LINES','SHIFTS_CALENDAR','CONSTRAINTS_5M1E','PLANNING_MODE')),
            version_no INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','ACTIVE','ARCHIVED')),
            effective_from TEXT NOT NULL,
            payload_json {json_type} NOT NULL,
            change_summary TEXT NULL,
            created_by TEXT NOT NULL,
            approved_by TEXT NULL,
            created_at {ts_type} NOT NULL {now_default},
            activated_at {ts_type} NULL,
            UNIQUE (tenant_id, config_domain, version_no)
        )
        """
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS cfg_business_dictionary (
            id {id_col},
            tenant_id TEXT NOT NULL,
            term_code TEXT NOT NULL,
            display_name_zh TEXT NOT NULL,
            term_category TEXT NOT NULL CHECK (term_category IN ('TERM','KPI','FORMULA','RULE_PARAM')),
            plain_explanation_zh TEXT NOT NULL,
            formula_expression TEXT NULL,
            formula_inputs_json {json_type} NULL,
            version_no INTEGER NOT NULL DEFAULT 1,
            effective_from TEXT NOT NULL,
            preview_30d_impact_json {json_type} NULL,
            status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('DRAFT','ACTIVE','ARCHIVED')),
            updated_by TEXT NOT NULL,
            updated_at {ts_type} NOT NULL {now_default},
            UNIQUE (tenant_id, term_code, version_no)
        )
        """
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ai_experience_rules (
            id {id_col},
            tenant_id TEXT NOT NULL,
            rule_code TEXT NOT NULL,
            title_zh TEXT NOT NULL,
            raw_nl_text TEXT NOT NULL,
            constraint_strength TEXT NOT NULL DEFAULT 'SOFT' CHECK (constraint_strength IN ('SOFT','HARD')),
            priority_weight INTEGER NOT NULL DEFAULT 50 CHECK (priority_weight BETWEEN 1 AND 100),
            scope_json {json_type} NOT NULL,
            compiled_dsl_json {json_type} NOT NULL,
            conflict_check_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (conflict_check_status IN ('PENDING','PASSED','CONFLICT')),
            conflict_detail_json {json_type} NULL,
            status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','ACTIVE','DISABLED','ARCHIVED')),
            source_exception_id TEXT NULL,
            hit_count INTEGER NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL,
            approved_by TEXT NULL,
            created_at {ts_type} NOT NULL {now_default},
            updated_at {ts_type} NOT NULL {now_default},
            UNIQUE (tenant_id, rule_code)
        )
        """
    )


def parse_json_value(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, ValueError):
        return default


def dump_json_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)
