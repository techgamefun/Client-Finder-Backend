from collections.abc import Iterator
from time import perf_counter

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.request_metrics import get_request_metrics


_master_engine: Engine | None = None
_master_session_factory: sessionmaker[Session] | None = None
_master_url: str | None = None


def _start_master_request_sql_timer(
    connection,
    cursor,
    statement,
    parameters,
    execution_context,
    executemany,
) -> None:
    if get_request_metrics() is None:
        return
    connection.info.setdefault("_master_request_sql_start_times", []).append(
        perf_counter(),
    )


def _record_master_request_sql_time(
    connection,
    cursor,
    statement,
    parameters,
    execution_context,
    executemany,
) -> None:
    start_times = connection.info.get("_master_request_sql_start_times")
    if not start_times:
        return
    started_at = start_times.pop()
    metrics = get_request_metrics()
    if metrics is None:
        return
    metrics["master_sql_count"] += 1
    metrics["master_sql_duration_ms"] += (perf_counter() - started_at) * 1000


def _normalize_database_url(url: str) -> str:
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def get_master_session() -> Session:
    global _master_engine, _master_session_factory, _master_url

    url = settings.master_websites_db_url
    if not url:
        raise RuntimeError(
            "MASTER_WEBSITES_DB_URL must be configured for website operations."
        )
    normalized_url = _normalize_database_url(url)
    if normalized_url != _master_url:
        if _master_engine is not None:
            _master_engine.dispose()
        _master_engine = create_engine(normalized_url, pool_pre_ping=True)
        event.listen(
            _master_engine,
            "before_cursor_execute",
            _start_master_request_sql_timer,
        )
        event.listen(
            _master_engine,
            "after_cursor_execute",
            _record_master_request_sql_time,
        )
        _master_session_factory = sessionmaker(
            bind=_master_engine,
            autoflush=False,
            expire_on_commit=False,
        )
        _master_url = normalized_url
    if _master_session_factory is None:
        raise RuntimeError("Could not initialize the master website database.")
    return _master_session_factory()


def master_database_url() -> str:
    url = settings.master_websites_db_url
    if not url:
        raise RuntimeError("MASTER_WEBSITES_DB_URL must be configured.")
    return _normalize_database_url(url)


def dispose_master_engine() -> None:
    global _master_engine, _master_session_factory, _master_url
    if _master_engine is not None:
        _master_engine.dispose()
    _master_engine = None
    _master_session_factory = None
    _master_url = None


def master_engine_for_migrations() -> Engine:
    return create_engine(master_database_url(), pool_pre_ping=True)
