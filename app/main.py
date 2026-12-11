import asyncio
import logging

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.database import SessionLocal, database_url, engine
from app.http_clients import HTTPClientPool, install_http_client_pool, reset_http_client_pool
from app.auth_middleware import authenticate_request
from app.services.auth import validate_auth_configuration
from app.services.website_crawl_imports import (
    run_website_crawl_import_worker,
)
from app.services.website_analytics_snapshots import (
    run_website_analytics_snapshot_worker,
)
from app.services.job_retention import run_job_retention_worker
from app.services.website_analytics_index import (
    backfill_website_analytics_indexes,
)

from app.api.auth import router as auth_router
from app.api.media import router as media_router
from app.api.discovery import router as discovery_router
from app.api.excluded_domains import router as excluded_domains_router
from app.api.gmail import router as gmail_router
from app.api.email_campaigns import router as email_campaigns_router
from app.api.email_suppression import router as email_suppression_router
from app.api.email_templates import router as email_templates_router
from app.api.pagespeed import router as pagespeed_router
from app.api.platform_admin import router as platform_admin_router
from app.api.push_notifications import router as push_notifications_router
from app.api.user_preferences import router as user_preferences_router
from app.api.queue_events import router as queue_events_router
from app.api.overview import router as overview_router
from app.api.settings import router as settings_router
from app.api.google_oauth import router as google_oauth_router
from app.api.websites import router as websites_router
from app.api.website_crawler import (
    router as website_crawler_router,
    website_add_router,
)

try:
    from alembic import command
    from alembic.config import Config
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory
except ModuleNotFoundError:  # pragma: no cover - installed via requirements.txt
    command = None
    Config = None
    MigrationContext = None
    ScriptDirectory = None


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

logger = logging.getLogger(__name__)
PRE_CUTOVER_TENANT_REVISION = "d9e2f6a1c4b8"
TENANT_ANALYTICS_CUTOVER_REVISION = "f7e2a6c4b8d1"


def _revision_is_at_or_after(
    script: ScriptDirectory,
    current_revision: str | None,
    target_revision: str,
) -> bool:
    pending = [current_revision] if current_revision is not None else []
    seen: set[str] = set()
    while pending:
        revision_id = pending.pop()
        if revision_id == target_revision:
            return True
        if revision_id in seen:
            continue
        seen.add(revision_id)
        revision = script.get_revision(revision_id)
        if revision is None:
            continue
        parents = revision.down_revision
        if isinstance(parents, tuple):
            pending.extend(parents)
        elif parents is not None:
            pending.append(parents)
    return False


def should_auto_migrate() -> bool:
    return not database_url.startswith("sqlite")


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_auth_configuration()
    if should_auto_migrate() and not settings.master_websites_db_url:
        raise RuntimeError(
            "MASTER_WEBSITES_DB_URL must be configured for production."
        )
    if (
        should_auto_migrate()
        and command is not None
        and Config is not None
        and MigrationContext is not None
        and ScriptDirectory is not None
    ):
        master_alembic_cfg = Config("master_alembic.ini")
        logger.info("Starting master website database migrations.")
        command.upgrade(master_alembic_cfg, "head")
        logger.info("Master website database migrations completed.")
        alembic_cfg = Config("alembic.ini")
        script = ScriptDirectory.from_config(alembic_cfg)
        with engine.connect() as connection:
            current_revision = MigrationContext.configure(
                connection,
            ).get_current_revision()
        if not _revision_is_at_or_after(
            script,
            current_revision,
            TENANT_ANALYTICS_CUTOVER_REVISION,
        ):
            logger.info(
                "Applying tenant migrations through %s before the analytics "
                "backfill.",
                PRE_CUTOVER_TENANT_REVISION,
            )
            command.upgrade(alembic_cfg, PRE_CUTOVER_TENANT_REVISION)
            from app.scripts.backfill_master_website_links import (
                backfill_master_website_links,
            )

            linked_count = backfill_master_website_links()
            logger.info(
                "Copied shared website analytics for %s tenant websites.",
                linked_count,
            )
        logger.info("Starting tenant database migrations.")
        command.upgrade(alembic_cfg, "head")
        logging.getLogger().setLevel(logging.INFO)
        logger.info("Tenant database migrations completed.")
        indexed_count = backfill_website_analytics_indexes()
        if indexed_count:
            logger.info(
                "Backfilled analytics filter indexes for %s websites.",
                indexed_count,
            )

    http_client_pool = HTTPClientPool()
    app.state.http_client_pool = http_client_pool
    pool_token = install_http_client_pool(http_client_pool)
    website_import_worker = None
    website_analytics_worker = None
    job_retention_worker = None
    if settings.environment != "test":
        website_import_worker = asyncio.create_task(
            run_website_crawl_import_worker(app.state.session_factory),
        )
        website_analytics_worker = asyncio.create_task(
            run_website_analytics_snapshot_worker(app.state.session_factory),
        )
        job_retention_worker = asyncio.create_task(
            run_job_retention_worker(app.state.session_factory),
        )
    try:
        yield
    finally:
        if website_import_worker is not None:
            website_import_worker.cancel()
            try:
                await website_import_worker
            except asyncio.CancelledError:
                pass
        if website_analytics_worker is not None:
            website_analytics_worker.cancel()
            try:
                await website_analytics_worker
            except asyncio.CancelledError:
                pass
        if job_retention_worker is not None:
            job_retention_worker.cancel()
            try:
                await job_retention_worker
            except asyncio.CancelledError:
                pass
        reset_http_client_pool(pool_token)
        await http_client_pool.aclose()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    lifespan=lifespan,
)

frontend_origins = [
    origin.strip()
    for origin in settings.frontend_origins.split(",")
    if origin.strip()
]
app.state.frontend_origins = frontend_origins
app.state.session_factory = SessionLocal

app.add_middleware(
    CORSMiddleware,
    allow_origins=frontend_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
app.middleware("http")(authenticate_request)

app.include_router(
    auth_router,
    prefix="/api/v1",
)

app.include_router(
    media_router,
    prefix="/api/v1",
)

app.include_router(
    google_oauth_router,
    prefix="/api/v1",
)

app.include_router(
    gmail_router,
    prefix="/api/v1",
)

app.include_router(
    email_templates_router,
    prefix="/api/v1",
)

app.include_router(
    email_campaigns_router,
    prefix="/api/v1",
)

app.include_router(
    email_suppression_router,
    prefix="/api/v1",
)

app.include_router(
    discovery_router,
    prefix="/api/v1",
)

app.include_router(
    excluded_domains_router,
    prefix="/api/v1",
)

# Register the independent website crawler API.
app.include_router(
    website_crawler_router,
    prefix="/api/v1",
)

app.include_router(
    website_add_router,
    prefix="/api/v1",
)

app.include_router(
    websites_router,
    prefix="/api/v1",
)

app.include_router(
    pagespeed_router,
    prefix="/api/v1",
)

app.include_router(
    push_notifications_router,
    prefix="/api/v1",
)

app.include_router(
    user_preferences_router,
    prefix="/api/v1",
)

app.include_router(
    overview_router,
    prefix="/api/v1",
)

app.include_router(
    platform_admin_router,
    prefix="/api/v1",
)

app.include_router(
    queue_events_router,
    prefix="/api/v1",
)

app.include_router(
    settings_router,
    prefix="/api/v1",
)

@app.get("/health")
def health_check() -> dict[str, str]:
    return {
        "status": "ok",
        "environment": settings.environment,
    }
