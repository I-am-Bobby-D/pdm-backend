import os

from alembic import context
from sqlalchemy import create_engine, pool
from sqlmodel import SQLModel

import models  # Registers the application tables in SQLModel.metadata.


def run_migrations():
    db_url = os.environ.get("DB_URL")
    if not db_url or not db_url.strip():
        raise RuntimeError("Set DB_URL explicitly before running Alembic.")

    options = {
        "target_metadata": SQLModel.metadata,
        "render_as_batch": True,
        "transactional_ddl": True,
    }

    if context.is_offline_mode():
        context.configure(url=db_url, literal_binds=True, **options)
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_engine(db_url, poolclass=pool.NullPool)
    try:
        with engine.begin() as connection:
            if connection.dialect.name == "sqlite":
                connection.exec_driver_sql("PRAGMA busy_timeout=5000")
                # Batch replacement drops the original parent table. This
                # private connection checks references before and after rebuild.
                connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
                # sqlite3's legacy transaction mode does not BEGIN for DDL.
                connection.exec_driver_sql("BEGIN")
            context.configure(connection=connection, **options)
            context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
