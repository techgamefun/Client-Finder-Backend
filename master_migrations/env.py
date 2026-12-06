from alembic import context

from app.master_database import master_database_url, master_engine_for_migrations
from app.master_models import MasterBase
from app import master_models


config = context.config
target_metadata = MasterBase.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=master_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = master_engine_for_migrations()
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
