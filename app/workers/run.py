import asyncio
import logging
from contextlib import suppress

from app.database import SessionLocal
from app.http_clients import HTTPClientPool, install_http_client_pool, reset_http_client_pool
from app.services.crawl.website_crawl_imports import (
    run_website_crawl_import_worker,
)
from app.services.job_retention import run_job_retention_worker
from app.services.websites.website_analytics_snapshots import (
    run_website_analytics_snapshot_worker,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)


async def run() -> None:
    pool = HTTPClientPool()
    token = install_http_client_pool(pool)
    tasks = [
        asyncio.create_task(run_website_crawl_import_worker(SessionLocal)),
        asyncio.create_task(
            run_website_analytics_snapshot_worker(SessionLocal)
        ),
        asyncio.create_task(run_job_retention_worker(SessionLocal)),
    ]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        reset_http_client_pool(token)
        await pool.aclose()


def main() -> None:
    asyncio.run(run())
