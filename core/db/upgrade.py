"""
Bring a SQLite database file up to the schema this code expects.

The app creates its own database, so its owner cannot be expected to run
Alembic: every start checks the recorded revision and applies what is missing.
Builds before this module created tables without recording a revision; for
those files the revision is worked out by comparing the real columns with what
each migration produces, never assumed.

Postgres is deliberately not handled here. Its operator runs
``alembic upgrade head`` (see ``docs/OPERATIONS.md``).
"""

from __future__ import annotations

import itertools
import logging
import sqlite3
import threading
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.engine import URL, Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool
from sqlmodel import SQLModel, create_engine

from alembic import command

from ..atomic import atomic_write

logger = logging.getLogger(__name__)

_SCRIPTS = Path(__file__).resolve().parents[2] / "alembic"
#: How long to wait for another session's upgrade or write to finish.
_LOCK_TIMEOUT_SECONDS = 30
# Alembic's ``op``/``context`` are process-wide, so threads take turns; between
# processes the database's own write lock does the same job.
_lock = threading.Lock()

#: Table name -> its (column, nullable) pairs.
Shape = dict[str, frozenset[tuple[str, bool]]]


class DatabaseUpgradeError(SQLAlchemyError):
    """The database cannot be used by this version; the message says why."""


def _config(connection: Connection | None = None) -> Config:
    config = Config()
    # Config values are %-interpolated, and a checkout path may contain one.
    config.set_main_option("script_location", str(_SCRIPTS).replace("%", "%%"))
    config.set_main_option("path_separator", "os")
    config.attributes["connection"] = connection
    return config


@lru_cache(maxsize=1)
def _script() -> ScriptDirectory:
    return ScriptDirectory.from_config(_config())


def _shape(connection: Connection) -> Shape:
    """What the app's own tables look like now; other tables are ignored."""
    inspector = inspect(connection)
    present = set(inspector.get_table_names()) & set(SQLModel.metadata.tables)
    return {
        table: frozenset(
            (column["name"], bool(column["nullable"]))
            for column in inspector.get_columns(table)
        )
        for table in present
    }


@lru_cache(maxsize=1)
def _known_shapes() -> tuple[tuple[str, Shape], ...]:
    """The shape after each migration, oldest first, from a scratch database."""
    shapes = []
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            for revision in reversed(list(_script().walk_revisions())):
                revision.module.upgrade()
                shapes.append((revision.revision, _shape(connection)))
    engine.dispose()
    return tuple(shapes)


def record_missing_revision(connection: Connection) -> str | None:
    """Record the revision of a database created before revisions were stored.

    Returns the revision, or ``None`` when there is nothing to work out (no
    tables yet, or a revision is already recorded). The caller commits.

    Some migrations leave SQLite's columns unchanged, so several revisions can
    look alike. The oldest match is used: repeating such a migration is safe,
    skipping one is not.
    """
    context = MigrationContext.configure(connection)
    if context.get_current_heads():
        return None
    shape = _shape(connection)
    if not shape:
        return None
    for revision, known in _known_shapes():
        if shape == known:
            context.stamp(_script(), revision)
            return revision
    raise DatabaseUpgradeError(
        "This database does not match any version of CareerAgent, so it was left "
        "unchanged. Restore a backup, or point DATABASE_URL at another file. If you "
        "changed the tables yourself, record the version they correspond to with "
        "'alembic stamp <revision>' and start again."
    )


def _is_populated(connection: Connection) -> bool:
    return any(
        connection.exec_driver_sql(f'SELECT 1 FROM "{table}" LIMIT 1').first()
        for table in _shape(connection)
    )


def _back_up(path: Path, revision: str) -> Path:
    """Copy the committed content, WAL included, to a new private file."""
    # A .db name keeps the copy inside the ignore rules for local databases.
    suffix = path.suffix or ".db"
    names = itertools.chain([""], (f"-{n}" for n in itertools.count(2)))
    target = next(
        candidate
        for extra in names
        if not (
            candidate := path.with_name(f"{path.stem}.backup-{revision}{extra}{suffix}")
        ).exists()
    )
    with atomic_write(target) as handle:
        with (
            closing(sqlite3.connect(path, timeout=_LOCK_TIMEOUT_SECONDS)) as source,
            closing(sqlite3.connect(handle.name)) as copy,
        ):
            source.backup(copy)
    return target


def bring_to_head(url: URL, path: Path) -> None:
    """Create or upgrade the SQLite file at ``path``; do nothing when current.

    Everything happens in one transaction that holds SQLite's write lock, so a
    failure rolls back to the original content and a second session waits, then
    finds the work done.
    """
    engine = create_engine(
        url,
        poolclass=NullPool,
        connect_args={"timeout": _LOCK_TIMEOUT_SECONDS},
        hide_parameters=True,  # a failure's text is shown and gets reported
    )
    head = _script().get_current_head()
    assert head is not None
    with _lock, engine.connect() as connection:
        if MigrationContext.configure(connection).get_current_heads() == (head,):
            return
        connection.rollback()  # end the read before asking for the write lock
        # SQLite rebuilds a table to alter it, which must not look like deleting
        # every row that others refer to. No effect once a transaction is open.
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.exec_driver_sql("BEGIN IMMEDIATE")

        context = MigrationContext.configure(connection)
        heads = context.get_current_heads()
        if not heads and not _shape(connection):
            SQLModel.metadata.create_all(connection)
            context.stamp(_script(), head)
        elif heads != (head,):
            _upgrade(connection, path, heads, head)
        connection.commit()


def _upgrade(
    connection: Connection, path: Path, heads: tuple[str, ...], head: str
) -> None:
    known = {revision.revision for revision in _script().walk_revisions()}
    if not known.issuperset(heads):
        raise DatabaseUpgradeError(
            f"This database was last used by a newer version of CareerAgent (database "
            f"revision {', '.join(heads)}). Update the app before opening it. "
            "Nothing was changed."
        )
    revision = heads[0] if heads else record_missing_revision(connection)
    if revision is None or revision == head:
        return
    backup: Path | None = None
    try:
        if _is_populated(connection):
            backup = _back_up(path, revision)
        command.upgrade(_config(connection), "head")
        connection.commit()  # here, since a full disk may only show now
    except Exception as exc:
        if backup is not None:
            # The original is intact, and every retry would add another copy.
            backup.unlink(missing_ok=True)
        raise DatabaseUpgradeError(
            f"The database could not be upgraded from revision {revision} and was "
            f"left unchanged ({type(exc).__name__}: {exc})."
        ) from exc
    logger.info("Database upgraded from revision %s to %s", revision, head)
    if backup is not None:
        logger.info("The previous database was kept as %s", backup.name)
