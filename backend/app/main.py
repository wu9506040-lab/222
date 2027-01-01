"""产销一体智能平台 FastAPI 主入口（含结构化日志、X-Request-ID 追踪、分布式定时锁与生产安全检查）。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from collections import defaultdict, deque
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.app.api.deps import ok
from backend.app.api.routes import router as v1_router
from backend.app.config import APP_VERSION, BRAND_NAME, get_settings
from backend.app.db.adapter import acquire_distributed_lock, bootstrap_lock, get_dialect
from backend.app.db.connection import db_read_session, db_session, get_connection, init_db, is_seeded, now_iso
from backend.app.db.tenant_context import (
    reset_current_tenant,
    set_current_tenant,
    validate_tenant_slug,
)
from backend.app.services import (
    aps,
    aps_closed_loop,
    aps_orchestrator,
    autonomy_and_docs,
    cleaning_orchestrator,
    cockpit,
    config_center,
    consensus,
    connectors,
    data_hub,
    demand_orchestrator,
    enterprise_kb_bridge,
    factor_studio,
    fva_audit,
    governance_center,
    importer,
    industry_intel,
    job_runner,
    notifications,
    planning_policy,
    profiles,
    sandbox_engine,
    sop,
    tracing,
    weather,
)

logger = logging.getLogger("smart_mfg.platform")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)


def _log_json(level: str, event: str, **fields: Any) -> None:
    payload = {"ts": now_iso(), "level": level, "event": event, **fields}
    logger.info(json.dumps(payload, ensure_ascii=False, default=str))


_WEAK_SECRET_TEMPLATES = frozenset({
    "please-set-a-32-char-random-secret-key",
    "change_me_strong_password",
    "change-me",
    "secret",
})


def _check_production_security() -> None:
    settings = get_settings()
    if settings.platform_env == "production":
        sec = os.environ.get("PLATFORM_SECRET_KEY", "").strip()
        if len(sec) < 32 or sec.lower() in _WEAK_SECRET_TEMPLATES:
            raise RuntimeError(
                "生产环境启动阻断（P1 #085）：必须配置长度 >= 32 位且非默认模板的强随机 PLATFORM_SECRET_KEY"
            )


def ensure_platform_ready() -> None:
    """三层解耦启动链（WP-D1）：
    - Layer A（schema-only，必跑）：建表/补列/索引，绝不写入任何业务行；
    - Layer B（系统必需定义，必跑）：策略/算子定义/空结构，0 业务行；
    - Layer C（演示包，仅 PLATFORM_BOOTSTRAP=demo 且种子门禁放行时执行）：blank 模式 0 业务行、0 食品演示数据。
    P1 种子门禁：SCM_DATA_SOURCE=doris 硬阻断本地演示种子；local 模式需显式 SCM_ALLOW_DEMO_SEED=true。
    """
    from backend.app.db.seed_state import demo_seed_allowed, get_scm_data_source

    _check_production_security()
    lock_conn = get_connection()
    try:
        with bootstrap_lock(lock_conn, "platform_bootstrap"):
            settings_now = get_settings()
            is_blank = settings_now.bootstrap_mode == "blank"
            seed_gate_open = demo_seed_allowed()
            data_source = get_scm_data_source()
            init_db()
            with db_session() as conn:
                from backend.app.db.seed_state import ensure_seed_state_table
                from backend.app.services import (
                    aps as _aps_sync,
                    aps_enterprise_constraints,
                    core_loop,
                    data_foundation,
                    events as _events_unit,
                    medium_factory_scale,
                    safety_stock_engine,
                    v14_1_audit_fix,
                )

                dialect = get_dialect(conn)
                # ── Layer A: schema-only (0 business rows) ─────────────────────
                if seed_gate_open:
                    ensure_seed_state_table(conn)
                from backend.app.db import migrations as _mig_layer_a

                _mig_layer_a.ensure_v4_schema_columns(conn)
                core_loop.ensure_v8_schema(conn)
                config_center.ensure_config_center_schema(conn)
                weather.ensure_tables(conn)
                industry_intel.ensure_tables(conn)
                aps_enterprise_constraints.ensure_v13_tables(conn, seed_demo=False)
                if seed_gate_open:
                    consensus.ensure_commercial_seed(conn, force_demo_seed=False)
                    sop.ensure_inventory_health_seeded(conn, force_demo_seed=False)
                safety_stock_engine.ensure_event_calendar_seeded(conn, force_demo_seed=False)
                safety_stock_engine.ensure_safety_stock_seeded(conn)

                # ── Layer B: system policies & operator definitions (0 biz rows) ─
                planning_policy.ensure_planning_policy_seeded(conn)
                from backend.app.services import feature_registry as _feat_reg_boot

                _feat_reg_boot.ensure_feature_registry_table(conn)
                aps_orchestrator.ensure_aps_orchestration_seeded(conn)
                demand_orchestrator.ensure_demand_orchestration_seeded(conn)
                cleaning_orchestrator.ensure_cleaning_seeded(conn)
                factor_studio.ensure_factor_studio_seeded(conn)
                autonomy_and_docs.ensure_autonomy_and_schedule_seeded(conn)
                data_hub.ensure_data_hub_seeded(conn)
                enterprise_kb_bridge.ensure_external_kb_seeded(conn)
                governance_center.ensure_governance_center_seeded(conn)
                notifications._ensure_tables(conn)
                if dialect == "sqlite":
                    from backend.app.db import schema_guards as _schema_guards

                    _schema_guards.ensure_schema_on_write_triggers(conn)

                # ── Layer C: demo pack (ONLY when PLATFORM_BOOTSTRAP=demo and seed gate open) ───
                if not is_blank and seed_gate_open:
                    from backend.app.db.seed_state import get_seed_state
                    from backend.app.services import demo_pack, food_factory_seed

                    bundled_sqlite = settings_now.var_dir / "platform.db"
                    if not is_seeded(conn) and get_seed_state(conn, demo_pack.DEMO_PACK_KEY) is None:
                        if dialect == "postgresql" and bundled_sqlite.is_file():
                            from backend.scripts.migrate_sqlite_to_pg import migrate as migrate_sqlite_to_pg

                            _log_json("INFO", "pg_auto_migrate_start", source=str(bundled_sqlite))
                            migrate_sqlite_to_pg(bundled_sqlite, settings_now.database_url)
                            _log_json("INFO", "pg_auto_migrate_done", source=str(bundled_sqlite))
                        else:
                            demo_pack.install_demo_pack(conn, actor="bootstrap")
                    else:
                        # 存量 demo 库增量迁移兼容（只补缺失标记，绝不清用户库存）
                        prof_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM sku_profiles").fetchone()["c"])
                        if prof_cnt == 0:
                            ent = conn.execute("SELECT active_batch_id FROM enterprise_config WHERE id = 1").fetchone()
                            bid = str(ent["active_batch_id"]) if (ent and ent["active_batch_id"]) else "B20261207-03"
                            profiles.generate_profiles_for_batch(conn, bid, generated_by="seed-bootstrap")
                        _events_unit.normalize_event_units(conn)
                        data_foundation.ensure_v7_foundation(conn)
                        data_foundation.ensure_v74_integrity(conn)
                        food_factory_seed.ensure_v11_food_factory_foundation(conn)
                        medium_factory_scale.ensure_v14_medium_factory_scale(conn)
                        aps_enterprise_constraints.ensure_v13_tables(conn, seed_demo=True)
                        v14_1_audit_fix.ensure_v14_1_audit_recalibration(conn)
                        from datetime import date as _date_demo
                        from backend.app.services import aps_cpsat as _aps_cp_demo, aps_solver as _aps_sv_demo

                        _aps_cp_demo.ensure_routing_and_matrix_seeded(conn, force_demo_seed=True)
                        _aps_sv_demo._normalize_legacy_downtime_seeds(conn, _date_demo(2026, 12, 7))
                        _aps_sync.sync_all_work_order_material_etas(conn)
                        from backend.app.services import inventory_truth as _inv_tr_demo

                        _inv_tr_demo.ensure_material_lots_seeded(conn)
                        demo_pack.ensure_demo_post_migration_backfills(conn)
                        weather.ensure_weather_factor_pool(conn)
                        tracing.ensure_demo_traces(conn)
                    from backend.app.db import wave4a_seed as _w4a_seed
                    _w4a_seed.ensure_wave4a_demo_seeded(conn)
                    from backend.app.db import wave4b_seed as _w4b_seed
                    _w4b_seed.ensure_wave4b_demo_seeded(conn)
                    from backend.app.db import wave4c_seed as _w4c_seed
                    _w4c_seed.ensure_wave4c_demo_seeded(conn)
                elif is_blank:
                    # blank 模式下清除默认演示企业名，确保 0 业务痕迹
                    ent_row = conn.execute("SELECT enterprise_name FROM enterprise_config WHERE id = 1").fetchone()
                    if ent_row and "鼎峰" in str(ent_row["enterprise_name"] or "") and not is_seeded(conn):
                        conn.execute("UPDATE enterprise_config SET enterprise_name = '', active_batch_id = '' WHERE id = 1")
                else:
                    _log_json(
                        "INFO",
                        "demo_seed_gate_blocked",
                        data_source=data_source,
                        allow_demo_seed=bool(settings_now.scm_allow_demo_seed),
                        reason="SCM_DATA_SOURCE=doris 或 local 未显式 SCM_ALLOW_DEMO_SEED=true，跳过 Layer C 本地演示种子",
                    )

                recovered = job_runner.recover_stale_jobs(conn)
                _log_json(
                    "INFO",
                    "platform_ready",
                    dialect=dialect,
                    env=settings_now.platform_env,
                    bootstrap_mode=settings_now.bootstrap_mode,
                    data_source=data_source,
                    seed_gate_open=seed_gate_open,
                    recovered_jobs=recovered,
                )
    finally:
        lock_conn.close()


async def _auto_plan_scheduler_loop() -> None:
    """多 Worker 安全的后台定时调度协程：抢占数据库分布式锁后执行定时跑批与 Outbox 补偿重试。"""
    while True:
        await asyncio.sleep(60)
        try:
            with db_session() as conn:
                if acquire_distributed_lock(conn, "auto_plan_scheduler", ttl_seconds=55):
                    from backend.app.services import plan_branch

                    autonomy_and_docs.check_and_run_due_schedule(conn)
                    plan_branch.process_due_branch_notifications(conn)
                    plan_branch.process_due_branch_auto_merges(conn)
                    plan_branch.process_due_branch_escalations(conn)
                    connectors.process_pending_outbox(conn, limit=10)
        except Exception as exc:
            _log_json("ERROR", "scheduler_tick_error", error=str(exc))


def _prefetch_external_caches() -> None:
    """在不持有写事务的前提下预抓取天气/情报外部数据，避免外部网络耗时阻塞业务接口。"""
    conn = get_connection()
    try:
        is_sqlite = get_dialect(conn) == "sqlite"
        if is_sqlite:
            # autocommit：每次缓存写入立即提交，网络请求期间不占用 SQLite 写锁
            conn.isolation_level = None
        try:
            weather.ensure_tables(conn)
            if is_sqlite:
                weather.prefetch_business_weather_caches(conn)
        except Exception as exc:  # noqa: BLE001
            _log_json("WARNING", "external_weather_prefetch_error", error=str(exc))
        try:
            industry_intel.refresh_if_stale(conn)
        except Exception as exc:  # noqa: BLE001
            _log_json("WARNING", "external_intel_refresh_error", error=str(exc))
    finally:
        conn.close()


def _run_external_refresh_once() -> None:
    """同步执行外部天气/情报抓取，供后台线程调用，避免阻塞 FastAPI 事件循环。"""
    try:
        locked = False
        with db_session() as conn:
            locked = acquire_distributed_lock(conn, "external_signal_refresh", ttl_seconds=600)
        if not locked:
            return
        try:
            _prefetch_external_caches()
        except Exception as exc:  # noqa: BLE001
            _log_json("WARNING", "external_prefetch_error", error=str(exc))
        with db_session() as conn:
            weather.apply_weather_to_forecast(conn)
    except Exception as exc:
        _log_json("WARNING", "external_refresh_error", error=str(exc))


def _warmup_hot_caches() -> None:
    """启动后后台顺序预热核心只读缓存，避免首访并发击穿导致 30s+ 超时。"""
    active_ver: str | None = None
    try:
        from backend.app.services import forecasting as _fc_warm

        with db_read_session() as conn:
            active_ver = _fc_warm._resolve_version(conn, None)
    except Exception as exc:  # noqa: BLE001
        _log_json("WARNING", "cache_warmup_version_error", error=str(exc))
    jobs: list[tuple[str, Any]] = [
        ("aps", lambda c: aps.get_aps_overview(c, factory="all", horizon_days=14)),
        ("cockpit", lambda c: cockpit.get_cockpit_overview(c, version=active_ver, factory="all", category="all", mode="adj", horizon_weeks=104)),
        ("cockpit_12w", lambda c: cockpit.get_cockpit_overview(c, version=active_ver, factory="all", category="all", mode="adj", horizon_weeks=12)),
        ("consensus_board", lambda c: consensus.get_consensus_board(c, version=active_ver, factory="all")),
        ("demand_scope", lambda c: consensus.get_scope(c, version=active_ver, factory="all", horizon_weeks=52)),
        ("sop_health", lambda c: sop.get_inventory_health_v3(c, version=active_ver, factory="all", warehouse="all", category="all", horizon_weeks=8)),
        ("notifications", lambda c: notifications.list_notifications(c, factory="all")),
    ]
    t0 = time.perf_counter()
    for name, fn in jobs:
        try:
            with db_read_session() as conn:
                fn(conn)
        except Exception as exc:  # noqa: BLE001
            _log_json("WARNING", "cache_warmup_error", target=name, error=str(exc))
    _log_json("INFO", "cache_warmup_done", elapsed_ms=int((time.perf_counter() - t0) * 1000))


async def _startup_cache_warmup_task() -> None:
    if (
        os.environ.get("PYTEST_CURRENT_TEST")
        or os.environ.get("PLATFORM_DISABLE_STARTUP_WARMUP") == "1"
        or get_settings().bootstrap_mode == "blank"
    ):
        return
    await asyncio.sleep(0.5)
    await asyncio.to_thread(_warmup_hot_caches)


async def _external_refresh_loop() -> None:
    """v12 外部环境信号后台刷新：启动 45 秒后首次抓取天气并融合预测、刷新行业情报；此后每 30 分钟检查一次。"""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("PLATFORM_DISABLE_EXTERNAL_REFRESH") == "1":
        return
    first = True
    while True:
        await asyncio.sleep(45 if first else 1800)
        first = False
        await asyncio.to_thread(_run_external_refresh_once)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if os.environ.get("PYTEST_SKIP_LIFESPAN_BOOTSTRAP") == "1":
        yield
        return
    ensure_platform_ready()
    task = asyncio.create_task(_auto_plan_scheduler_loop())
    ext_task = asyncio.create_task(_external_refresh_loop())
    warm_task = asyncio.create_task(_startup_cache_warmup_task())
    try:
        yield
    finally:
        task.cancel()
        ext_task.cancel()
        warm_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        with contextlib.suppress(asyncio.CancelledError):
            await ext_task
        with contextlib.suppress(asyncio.CancelledError):
            await warm_task


app = FastAPI(
    title=f"{BRAND_NAME} API",
    version=APP_VERSION,
    description="需求预测 → 产销协同 (S&OP) → 智能排产 (APS) → 执行闭环 + 受控 AI Agent Harness",
    lifespan=lifespan,
)


_SAFE_REQ_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_RL_LOCK = threading.Lock()
_RL_BUCKETS: dict[str, deque[float]] = defaultdict(deque)
_HTTP_METRICS_LOCK = threading.Lock()
_HTTP_METRICS: dict[str, int] = {"requests_total": 0, "errors_5xx": 0, "rate_limited_429": 0}


def _sanitize_header_id(raw: str | None) -> str:
    val = (raw or "").strip()
    if val and _SAFE_REQ_ID_RE.match(val):
        return val
    return f"REQ-{uuid.uuid4().hex[:10].upper()}"


def _check_rate_limit(client_ip: str, path: str) -> int | None:
    """轻量滑窗限流（#098）：对高开销/敏感端点限速，返回 Retry-After 秒数或 None。"""
    if os.environ.get("PLATFORM_RATE_LIMIT_DISABLED", "").strip() == "1":
        return None
    limit_cfg: tuple[str, int, int] | None = None
    if path.endswith("/auth/login"):
        limit_cfg = ("login", int(os.environ.get("RL_LOGIN_PER_MIN", "30") or 30), 60)
    elif "/agent/chat" in path:
        limit_cfg = ("agent", int(os.environ.get("RL_AGENT_PER_MIN", "60") or 60), 60)
    elif "/ops/exports/" in path:
        limit_cfg = ("export", int(os.environ.get("RL_EXPORT_PER_MIN", "60") or 60), 60)
    elif "/jobs/auto-plan" in path:
        limit_cfg = ("autoplan", int(os.environ.get("RL_AUTOPLAN_PER_MIN", "30") or 30), 60)
    if limit_cfg is None:
        return None
    bucket_name, max_req, win_sec = limit_cfg
    now_t = time.monotonic()
    key = f"{bucket_name}:{client_ip}"
    with _RL_LOCK:
        dq = _RL_BUCKETS[key]
        while dq and now_t - dq[0] >= win_sec:
            dq.popleft()
        if len(dq) >= max_req:
            return max(1, int(win_sec - (now_t - dq[0])))
        dq.append(now_t)
    return None


@app.exception_handler(Exception)
async def global_unhandled_exception_handler(request: Request, exc: Exception):
    req_id = _sanitize_header_id(request.headers.get("X-Request-ID"))
    _log_json("ERROR", "unhandled_exception", request_id=req_id, path=request.url.path, err_type=type(exc).__name__)
    with _HTTP_METRICS_LOCK:
        _HTTP_METRICS["errors_5xx"] += 1
    return JSONResponse(
        status_code=500,
        content={"code": "INTERNAL_ERROR", "message": "服务内部异常，请联系管理员排查", "request_id": req_id},
        headers={"X-Request-ID": req_id},
    )


@app.middleware("http")
async def request_id_and_json_log_middleware(request: Request, call_next):
    req_id = _sanitize_header_id(request.headers.get("X-Request-ID"))
    trace_id, t_tok, s_tok = tracing.bind_trace(_sanitize_header_id(request.headers.get("X-Trace-ID") or req_id))
    client_ip = request.client.host if request.client else "unknown"
    retry_after = _check_rate_limit(client_ip, request.url.path)
    if retry_after is not None:
        tracing.unbind_trace(t_tok, s_tok)
        with _HTTP_METRICS_LOCK:
            _HTTP_METRICS["rate_limited_429"] += 1
        return JSONResponse(
            status_code=429,
            content={"code": "RATE_LIMITED", "message": "请求过于频繁，请稍后重试", "request_id": req_id},
            headers={"Retry-After": str(retry_after), "X-Request-ID": req_id},
        )
    t0 = time.perf_counter()
    raw_tenant = (request.headers.get("X-Tenant-Id") or "").strip().lower()
    clean_tenant: str | None = None
    if raw_tenant and raw_tenant != "default":
        try:
            clean_tenant = validate_tenant_slug(raw_tenant)
        except ValueError as exc:
            tracing.unbind_trace(t_tok, s_tok)
            return JSONResponse(
                status_code=422,
                content={"code": "INVALID_TENANT_ID", "message": str(exc), "request_id": req_id},
                headers={"X-Request-ID": req_id},
            )
        from backend.app.db import security as _sec
        from backend.app.services import tenant_manager as _tm

        primary_db = get_settings().db_path
        if raw_tenant != "default":
            from backend.app.config import get_settings as _cfg_get_settings

            primary_db = _cfg_get_settings().db_path
        exists = False
        try:
            if primary_db.is_file() or get_dialect() == "postgresql":
                with db_read_session(primary_db) as _tconn:
                    exists = _tm.tenant_exists_and_active(_tconn, clean_tenant)
        except Exception as _texc:
            _log_json("WARNING", "tenant_registry_check_error", tenant=clean_tenant, error=str(_texc))
        if not exists:
            tracing.unbind_trace(t_tok, s_tok)
            return JSONResponse(
                status_code=404,
                content={
                    "code": "TENANT_NOT_FOUND",
                    "message": f"租户「{clean_tenant}」不存在或已停用（拒绝自动创建空库）",
                    "request_id": req_id,
                },
                headers={"X-Request-ID": req_id},
            )
        req_path = request.url.path
        if req_path.startswith("/api/v1/") and req_path != "/api/v1/auth/login" and not req_path.startswith("/api/v1/platform/tenants"):
            auth_hdr = request.headers.get("Authorization") or ""
            raw_tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
            if not raw_tok:
                raw_tok = (request.headers.get("X-Platform-Token") or "").strip()
            verified = _sec.verify_session_token(raw_tok) if raw_tok else None
            if not verified:
                tracing.unbind_trace(t_tok, s_tok)
                return JSONResponse(
                    status_code=401,
                    content={
                        "code": "TENANT_AUTH_REQUIRED",
                        "message": "访问隔离租户必须携带有效的会话令牌",
                        "request_id": req_id,
                    },
                    headers={"X-Request-ID": req_id},
                )
            tok_tenant = str(verified.get("tenant_id") or "default").strip().lower() or "default"
            if tok_tenant != clean_tenant:
                tracing.unbind_trace(t_tok, s_tok)
                return JSONResponse(
                    status_code=403,
                    content={
                        "code": "TENANT_FORBIDDEN",
                        "message": f"会话令牌绑定租户（{tok_tenant}）与请求头 X-Tenant-Id（{clean_tenant}）不一致，跨租户访问已拦截",
                        "request_id": req_id,
                    },
                    headers={"X-Request-ID": req_id},
                )
    tenant_tok = set_current_tenant(clean_tenant)
    try:
        response = await call_next(request)
    finally:
        reset_current_tenant(tenant_tok)
        tracing.unbind_trace(t_tok, s_tok)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    response.headers["X-Request-ID"] = req_id
    response.headers["X-Trace-ID"] = trace_id
    # #099 HTTP 安全响应头
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if get_settings().platform_env == "production":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    with _HTTP_METRICS_LOCK:
        _HTTP_METRICS["requests_total"] += 1
        if response.status_code >= 500:
            _HTTP_METRICS["errors_5xx"] += 1
    if request.url.path not in ("/health", "/metrics"):
        lvl = "ERROR" if response.status_code >= 500 else ("WARNING" if response.status_code >= 400 else "INFO")
        _log_json(
            lvl,
            "http_access",
            request_id=req_id,
            trace_id=trace_id,
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            elapsed_ms=elapsed_ms,
        )
    return response


_cors_origins = list(get_settings().cors_origins)
app.add_middleware(GZipMiddleware, minimum_size=1024)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials="*" not in _cors_origins,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Platform-Token", "X-Request-ID", "X-Trace-ID", "Idempotency-Key", "X-Tenant-Id"],
)

app.include_router(v1_router)


@app.get("/health")
def health() -> Any:
    s = get_settings()
    db_engine = "postgresql" if s.database_url.startswith(("postgresql://", "postgres://")) else "sqlite"
    db_ok = False
    db_err = ""
    try:
        with db_session() as conn:
            row = conn.execute("SELECT 1 AS ok").fetchone()
            db_ok = bool(row is not None)
    except Exception as exc:
        db_ok = False
        db_err = str(exc)
        _log_json("ERROR", "health_db_probe_failed", error=db_err)
    payload = {
        "status": "ok" if db_ok else "degraded",
        "service": "smart-mfg-plan-agent",
        "version": APP_VERSION,
        "db_engine": db_engine,
        "db_ok": db_ok,
        "env": s.platform_env,
    }
    if not db_ok:
        payload["error"] = "database_unavailable"
        return JSONResponse(status_code=503, content={"code": "SERVICE_UNAVAILABLE", "message": "数据库连接探测失败", "data": payload})
    return ok(payload)


@app.get("/metrics")
def prometheus_metrics() -> Any:
    """轻量 Prometheus 文本指标端点（#126）。"""
    from fastapi.responses import PlainTextResponse

    with _HTTP_METRICS_LOCK:
        snap = dict(_HTTP_METRICS)
    lines = [
        "# HELP smfg_http_requests_total Total HTTP requests handled",
        "# TYPE smfg_http_requests_total counter",
        f"smfg_http_requests_total {snap['requests_total']}",
        "# HELP smfg_http_errors_5xx_total Total HTTP 5xx responses",
        "# TYPE smfg_http_errors_5xx_total counter",
        f"smfg_http_errors_5xx_total {snap['errors_5xx']}",
        "# HELP smfg_http_rate_limited_total Total HTTP 429 rate-limited responses",
        "# TYPE smfg_http_rate_limited_total counter",
        f"smfg_http_rate_limited_total {snap['rate_limited_429']}",
    ]
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


# 生产/Docker 单端口部署：托管已构建的 React 前端静态资源（frontend/dist）与 SPA 路由回退
_FRONTEND_DIST = get_settings().project_root / "frontend" / "dist"
if (_FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(_FRONTEND_DIST / "assets")), name="frontend-assets")


@app.get("/{full_path:path}", include_in_schema=False)
def serve_frontend_spa(full_path: str):
    if full_path.startswith("api/") or full_path == "api":
        raise HTTPException(status_code=404, detail="API endpoint not found")
    if not _FRONTEND_DIST.is_dir():
        raise HTTPException(status_code=404, detail="Frontend dist not built; run Vite dev server or npm run build")
    candidate = (_FRONTEND_DIST / full_path).resolve()
    try:
        candidate.relative_to(_FRONTEND_DIST.resolve())
    except ValueError:
        raise HTTPException(status_code=404, detail="Invalid path")
    if full_path and candidate.is_file():
        return FileResponse(str(candidate))
    index_file = _FRONTEND_DIST / "index.html"
    if index_file.is_file():
        return FileResponse(str(index_file))
    raise HTTPException(status_code=404, detail="index.html not found")
