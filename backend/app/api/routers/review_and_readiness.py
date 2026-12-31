"""Wave 2C（Batch 2）子路由：实绩回流/导入模板/坏 CSV 校验、周期复盘、KPI 构成与历史、就绪门禁、老板汇报与限期只读分享。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from backend.app.api.auth_guard import (
    ROLE_COLLAB_ALL,
    ROLE_DATA_OR_DEMAND,
    require_authenticated,
    require_roles,
    trusted_actor_name,
)
from backend.app.api.deps import UploadTooLargeError, err, ok, read_upload_bytes_limited, safe_content_disposition
from backend.app.db.connection import db_read_session, db_session
from backend.app.services import review_and_readiness

router = APIRouter()


class ActualsCommitReq(BaseModel):
    job_id: str
    target_table: str | None = None
    column_mapping: dict[str, str] | None = None
    roll_as_of_date: bool = True


class CreateShareLinkReq(BaseModel):
    factory: str = "all"
    title: str = ""
    ttl_minutes: int = 60


@router.get("/actuals/status")
def actuals_status_api(_user: dict[str, Any] = Depends(require_authenticated)) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(review_and_readiness.get_actuals_feed_status(conn))


@router.get("/ingestion/catalog")
def ingestion_catalog_api(_user: dict[str, Any] = Depends(require_authenticated)) -> dict[str, Any]:
    return ok(review_and_readiness.get_ingestion_catalog())


@router.get("/actuals/templates/{table_name}")
def actuals_template_api(
    table_name: str,
    _user: dict[str, Any] = Depends(require_authenticated),
) -> Any:
    try:
        csv_text = review_and_readiness.build_table_template_csv(table_name)
    except ValueError as exc:
        return err("TEMPLATE_ERROR", str(exc), 404)
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": safe_content_disposition(f"{table_name}_template.csv")},
    )


@router.post("/ingestion/validate-csv")
async def validate_csv_api(
    file: UploadFile = File(...),
    target_table: str = Form(default="sales_history"),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        content = await read_upload_bytes_limited(file)
        return ok(
            review_and_readiness.validate_csv_upload(
                filename=file.filename or "upload.csv",
                content=content,
                target_table=target_table,
            )
        )
    except UploadTooLargeError as exc:
        return err("UPLOAD_TOO_LARGE", str(exc), 413)


@router.post("/actuals/commit")
def actuals_commit_api(
    body: ActualsCommitReq,
    user: dict[str, Any] = Depends(require_roles(*ROLE_DATA_OR_DEMAND)),
) -> Any:
    try:
        with db_session() as conn:
            return ok(
                review_and_readiness.commit_actuals_with_roll(
                    conn,
                    job_id=body.job_id,
                    target_table=body.target_table,
                    column_mapping=body.column_mapping,
                    roll_as_of_date=body.roll_as_of_date,
                    actor=trusted_actor_name(user),
                )
            )
    except ValueError as exc:
        return err("ACTUALS_COMMIT_ERROR", str(exc), 422)


@router.get("/review/periodic")
def review_periodic_api(
    period_type: str = Query(default="month"),
    period_key: str = Query(default=""),
    factory: str = Query(default="all"),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(
            review_and_readiness.get_periodic_review(
                conn,
                period_type=period_type,
                period_key=period_key,
                factory=factory,
            )
        )


@router.get("/review/periodic/export")
def review_periodic_export_api(
    period_type: str = Query(default="month"),
    period_key: str = Query(default=""),
    factory: str = Query(default="all"),
    fmt: str = Query(default="csv"),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> Response:
    with db_read_session() as conn:
        body, media, fname = review_and_readiness.export_periodic_review(
            conn,
            period_type=period_type,
            period_key=period_key,
            factory=factory,
            fmt=fmt,
        )
    return Response(
        content=body.encode("utf-8"),
        media_type=media,
        headers={"Content-Disposition": safe_content_disposition(fname)},
    )


@router.get("/review/kpi-breakdown")
def review_kpi_breakdown_api(
    kpi_key: str = Query(default="otd"),
    factory: str = Query(default="all"),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(review_and_readiness.get_kpi_breakdown_and_history(conn, kpi_key=kpi_key, factory=factory))


@router.post("/review/kpi-snapshots/record")
def review_kpi_record_snapshot_api(
    factory: str = Query(default="all"),
    period_type: str = Query(default="week"),
    _user: dict[str, Any] = Depends(require_roles(*ROLE_COLLAB_ALL)),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(review_and_readiness.record_kpi_snapshot(conn, factory=factory, period_type=period_type))


@router.get("/planning/readiness-gate")
def planning_readiness_gate_api(
    factory: str = Query(default="all"),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(review_and_readiness.check_schedule_readiness(conn, factory=factory))


@router.get("/executive/report-pack")
def executive_report_pack_api(
    factory: str = Query(default="all"),
    period_type: str = Query(default="month"),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> dict[str, Any]:
    with db_read_session() as conn:
        return ok(review_and_readiness.build_executive_report_pack(conn, factory=factory, period_type=period_type))


@router.get("/executive/report-pack/export")
def executive_report_pack_export_api(
    factory: str = Query(default="all"),
    fmt: str = Query(default="html"),
    _user: dict[str, Any] = Depends(require_authenticated),
) -> Response:
    with db_read_session() as conn:
        body, media, fname = review_and_readiness.export_executive_report_pack(conn, factory=factory, fmt=fmt)
    return Response(
        content=body.encode("utf-8"),
        media_type=media,
        headers={"Content-Disposition": safe_content_disposition(fname)},
    )


@router.post("/executive/share-links")
def executive_create_share_link_api(
    body: CreateShareLinkReq,
    user: dict[str, Any] = Depends(require_roles("管理层", "需求计划员", "排程主管", "数据管理员")),
) -> dict[str, Any]:
    with db_session() as conn:
        return ok(
            review_and_readiness.create_executive_share_link(
                conn,
                factory=body.factory,
                title=body.title,
                ttl_minutes=body.ttl_minutes,
                actor=trusted_actor_name(user),
            )
        )


@router.get("/executive/share/{token}")
def executive_get_share_link_api(token: str) -> Any:
    """公开限期只读分享链接（A30）：有效返回快照，过期返回 410，不存在返回 404。"""
    with db_read_session() as conn:
        status, data = review_and_readiness.get_executive_share_link(conn, token)
    if status == "not_found":
        return err("SHARE_NOT_FOUND", "分享链接不存在或已被撤销", 404)
    if status == "expired":
        return err("SHARE_EXPIRED", f"该分享链接已于 {data['expires_at'] if data else ''} 过期失效", 410)
    return ok(data)
