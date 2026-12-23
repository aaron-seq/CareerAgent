"""
Engine and session management.

``DATABASE_URL`` selects the backend. Defaults to a local SQLite file so the
app runs with zero setup; point it at Postgres (``postgresql+psycopg://...``)
in deployment. ``init_db`` creates a SQLite file or upgrades it to the current
schema. For any other backend it only creates missing tables: there the operator
runs Alembic.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from weakref import WeakSet

from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

# Import tables so they register on SQLModel.metadata before create_all.
from . import (
    tables,  # noqa: F401
    upgrade,
)

DEFAULT_URL = "sqlite:///careeragent.db"

_engine: Engine | None = None
# Engines whose SQLite file is known to be current: init_db runs before nearly
# every operation, and the check only has to happen once.
_current: WeakSet[Engine] = WeakSet()


def get_database_url() -> str:
    return os.environ.get("DATABASE_URL") or DEFAULT_URL


def get_engine() -> Engine:
    """Return the process-wide engine, creating it on first use."""
    global _engine
    if _engine is None:
        url = get_database_url()
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        _engine = create_engine(url, echo=False, connect_args=connect_args)
    return _engine


def reset_engine() -> None:
    """Drop the cached engine (tests use this to switch to a fresh DB)."""
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None


def _sqlite_file(engine: Engine) -> Path | None:
    """The file behind a SQLite engine; None for memory and other backends."""
    if engine.dialect.name != "sqlite":
        return None
    with engine.connect() as connection:
        # SQLite's own answer, so every spelling of an in-memory URL is covered.
        row = connection.exec_driver_sql("PRAGMA database_list").first()
    return Path(row[2]) if row and row[2] else None


def init_db(engine: Engine | None = None) -> None:
    """Make the schema usable: create it, or upgrade a SQLite file. Idempotent.

    Raises :class:`~core.db.upgrade.DatabaseUpgradeError`, with a message meant
    for the person, when an existing file cannot be upgraded safely.
    """
    engine = engine or get_engine()
    if engine in _current:
        return
    path = _sqlite_file(engine)
    if path is None:
        SQLModel.metadata.create_all(engine)
        return
    upgrade.bring_to_head(engine.url, path)
    _current.add(engine)


@contextmanager
def get_session(engine: Engine | None = None) -> Iterator[Session]:
    """Session context manager that commits on success, rolls back on error."""
    session = Session(engine or get_engine())
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
