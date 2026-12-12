import logging
from time import perf_counter
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import sessionmaker
from starlette.concurrency import run_in_threadpool

from app.database import SessionLocal
from app.http_clients import install_http_client_pool, reset_http_client_pool
from app.request_metrics import (
    RequestMetrics,
    begin_request_metrics,
    record_database_checkout,
    reset_request_metrics,
)
from app.services.auth import (
    ACCESS_TOKEN_COOKIE,
    validate_access_token,
)
from app.tenant_context import (
    TenantContext,
    reset_tenant_context,
    set_tenant_context,
)


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PLATFORM_ADMIN_TENANT_API_PREFIXES = (
    "/api/v1/discovery",
    "/api/v1/excluded-domains",
    "/api/v1/email-suppressions",
    "/api/v1/gmail",
    "/api/v1/overview",
    "/api/v1/websites",
    "/api/v1/crawler",
    "/api/v1/pagespeed",
    "/api/v1/orgs",
    "/api/v1/queue",
)
logger = logging.getLogger(__name__)


async def authenticate_request(request: Request, call_next):
    path = request.url.path
    is_api_request = path.startswith("/api/v1/")
    request_id = uuid4().hex if is_api_request else None
    if request_id is not None:
        request.state.request_id = request_id

    metrics: RequestMetrics | None = None
    metrics_token = None
    request_started_at = perf_counter()
    auth_duration_ms = 0.0
    tenant_token = None
    http_client_token = None
    response: Response
    try:
        if is_api_request:
            metrics, metrics_token = begin_request_metrics()

        http_client_pool = getattr(request.app.state, "http_client_pool", None)
        if http_client_pool is not None:
            http_client_token = install_http_client_pool(http_client_pool)

        origin_is_blocked = False
        if is_api_request and request.method not in SAFE_METHODS:
            origin = request.headers.get("origin")
            allowed_origins = {
                value.strip()
                for value in request.app.state.frontend_origins
                if value.strip()
            }
            origin_is_blocked = (
                origin is not None and origin not in allowed_origins
            )

        if origin_is_blocked:
            response = JSONResponse(
                status_code=403,
                content={"detail": "Request origin is not allowed."},
            )
        else:
            is_public_unsubscribe_path = path in {
                "/api/v1/unsubscribe",
                "/api/v1/unsubscribe/one-click",
            }
            token = request.cookies.get(ACCESS_TOKEN_COOKIE)
            context = None
            if token and not is_public_unsubscribe_path:
                session_factory: sessionmaker = getattr(
                    request.app.state,
                    "session_factory",
                    SessionLocal,
                )
                auth_started_at = perf_counter()
                context = await run_in_threadpool(
                    _validate_access_token,
                    session_factory,
                    token,
                )
                auth_duration_ms = (
                    perf_counter() - auth_started_at
                ) * 1000

            is_auth_path = path.startswith("/api/v1/auth/")
            is_google_oauth_callback = path == "/api/v1/gmail/callback"
            if (
                is_api_request
                and request.method != "OPTIONS"
                and not is_auth_path
                and not is_google_oauth_callback
                and not is_public_unsubscribe_path
                and context is None
            ):
                response = JSONResponse(
                    status_code=401,
                    content={"detail": "Authentication is required."},
                    headers={"WWW-Authenticate": "Cookie"},
                )
            else:
                if context is not None:
                    tenant_token = set_tenant_context(context)
                path_parts = path.strip("/").split("/")
                is_job_visibility_path = any(
                    "job" in part.casefold()
                    for part in path_parts
                )
                is_platform_admin_tenant_api = (
                    context is not None
                    and context.is_platform_admin
                    and any(
                        path == prefix
                        or path.startswith(f"{prefix}/")
                        for prefix in PLATFORM_ADMIN_TENANT_API_PREFIXES
                    )
                )
                if is_platform_admin_tenant_api:
                    response = JSONResponse(
                        status_code=403,
                        content={
                            "detail": (
                                "Platform administrators cannot access "
                                "tenant features."
                            ),
                        },
                    )
                elif (
                    is_api_request
                    and is_job_visibility_path
                    and context is not None
                    and not context.is_platform_admin
                ):
                    response = JSONResponse(
                        status_code=403,
                        content={
                            "detail": (
                                "Platform administrator privileges are "
                                "required to view or manage jobs."
                            ),
                        },
                    )
                else:
                    response = await call_next(request)

        response = _add_server_timing(
            response,
            metrics,
            auth_duration_ms,
            request_started_at,
        )
        if request_id is not None:
            response.headers["X-Request-ID"] = request_id
            _log_api_request(
                request.method,
                path,
                response.status_code,
                request_started_at,
                request_id,
            )
        return response
    except Exception as exc:
        if request_id is not None:
            _log_api_request(
                request.method,
                path,
                500,
                request_started_at,
                request_id,
                exception_type=type(exc).__name__,
            )
        raise
    finally:
        if tenant_token is not None:
            reset_tenant_context(tenant_token)
        if metrics_token is not None:
            reset_request_metrics(metrics_token)
        if http_client_token is not None:
            reset_http_client_pool(http_client_token)


def _log_api_request(
    method: str,
    path: str,
    status_code: int,
    request_started_at: float,
    request_id: str,
    *,
    exception_type: str | None = None,
) -> None:
    level = (
        logging.ERROR
        if status_code >= 500
        else logging.WARNING
        if status_code >= 400
        else logging.INFO
    )
    message = (
        "API request method=%s path=%s status=%s duration_ms=%.1f "
        "request_id=%s"
    )
    args: tuple[object, ...] = (
        method,
        path,
        status_code,
        (perf_counter() - request_started_at) * 1000,
        request_id,
    )
    if exception_type is not None:
        message += " exception_type=%s"
        args += (exception_type,)
    logger.log(level, message, *args)


def _validate_access_token(
    session_factory: sessionmaker,
    token: str,
) -> TenantContext | None:
    with session_factory() as db:
        tenant_context = db.info.pop("tenant_context", None)
        tenant_token = set_tenant_context(None)
        checkout_started_at = perf_counter()
        try:
            db.connection()
            record_database_checkout(
                (perf_counter() - checkout_started_at) * 1000,
            )
            return validate_access_token(token, db)
        finally:
            reset_tenant_context(tenant_token)
            if tenant_context is not None:
                db.info["tenant_context"] = tenant_context


def _add_server_timing(
    response: Response,
    metrics: RequestMetrics | None,
    auth_duration_ms: float,
    request_started_at: float,
) -> Response:
    if metrics is None:
        return response
    total_duration_ms = (perf_counter() - request_started_at) * 1000
    app_duration_ms = max(0.0, total_duration_ms - auth_duration_ms)
    response.headers["Server-Timing"] = (
        f"auth;dur={auth_duration_ms:.1f}, "
        f"db-checkout;dur={metrics['db_checkout_duration_ms']:.1f}, "
        f"db;dur={metrics['sql_duration_ms']:.1f};"
        f"desc=\"{metrics['sql_count']} queries\", "
        f"master-db;dur={metrics['master_sql_duration_ms']:.1f};"
        f"desc=\"{metrics['master_sql_count']} queries\", "
        f"redis;dur={metrics['redis_duration_ms']:.1f};"
        f"desc=\"{metrics['redis_request_count']} requests\", "
        f"app;dur={app_duration_ms:.1f}, "
        f"total;dur={total_duration_ms:.1f}"
    )
    return response
