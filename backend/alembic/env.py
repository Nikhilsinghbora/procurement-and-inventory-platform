from logging.config import fileConfig

from sqlalchemy import create_engine, pool

import app.models  # noqa: F401  (register all tables)
from alembic import context
from app.core.config import get_settings
from app.core.db import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _url() -> str:
    s = get_settings()
    return s.migration_database_url or s.database_url


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
            # Supabase: keep every table (including ones added later) out of the Data API.
            has_lockdown = connection.exec_driver_sql(
                "SELECT to_regprocedure('apex_supabase_lockdown()') IS NOT NULL"
            ).scalar()
            if has_lockdown:
                connection.exec_driver_sql("SELECT apex_supabase_lockdown()")


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
