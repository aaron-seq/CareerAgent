"""Alembic migration environment, wired to SQLModel metadata."""

from __future__ import annotations

import os

from dotenv import dotenv_values
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import Connection
from sqlmodel import SQLModel

from alembic import context

# Import the models package so every table registers on SQLModel.metadata.
from core.db import tables  # noqa: F401
from core.db.upgrade import record_missing_revision

config = context.config
target_metadata = SQLModel.metadata


def database_url() -> str:
    """The database the app itself would open: environment, then ``.env``.

    ``.env`` is read without loading its other settings into the process; the
    alembic.ini value is only the default local file.
    """
    url = os.environ.get("DATABASE_URL")
    if url is None:
        url = dotenv_values().get("DATABASE_URL")
    return url or config.get_main_option("sqlalchemy.url") or ""


def run_migrations_offline() -> None:
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,  # required for SQLite ALTER support
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # The app passes its own connection, already inside its transaction.
    connection = config.attributes.get("connection")
    if connection is not None:
        run_migrations(connection)
        return
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        if engine.dialect.name == "sqlite":
            # All or nothing, as in the app: the driver would commit every table
            # change, and an interrupted upgrade could then never be repeated.
            connection.exec_driver_sql("BEGIN")
            # A file from an older app has tables but no recorded revision;
            # without one, ``upgrade`` would try to create them again.
            running = getattr(config.cmd_opts, "cmd", None)
            if running and running[0].__name__ == "upgrade":
                record_missing_revision(connection)
        run_migrations(connection)
        connection.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
