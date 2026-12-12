import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def _load_migration():
    migration_path = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "versions"
        / "c3d8e1a4b705_add_latest_crawl_to_analytics_index.py"
    )
    spec = importlib.util.spec_from_file_location(
        "latest_crawl_migration",
        migration_path,
    )
    assert spec is not None
    assert spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_migration_is_idempotent_when_column_is_missing():
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    sa.Table(
        "website_analytics_indexes",
        metadata,
        sa.Column("website_id", sa.Uuid(as_uuid=True), primary_key=True),
    )
    metadata.create_all(engine)
    migration = _load_migration()

    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()

        columns = {
            column["name"]
            for column in sa.inspect(connection).get_columns(
                "website_analytics_indexes"
            )
        }

    assert "latest_crawled_at" in columns


def test_migration_is_idempotent_when_column_already_exists():
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    sa.Table(
        "website_analytics_indexes",
        metadata,
        sa.Column("website_id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("latest_crawled_at", sa.DateTime(timezone=True)),
    )
    metadata.create_all(engine)
    migration = _load_migration()

    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()

        columns = {
            column["name"]
            for column in sa.inspect(connection).get_columns(
                "website_analytics_indexes"
            )
        }

    assert "latest_crawled_at" in columns
