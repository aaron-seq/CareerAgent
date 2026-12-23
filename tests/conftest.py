"""Shared pytest fixtures.

A fixed encryption key is set at import time (before any crypto runs) so
encrypted columns are deterministic across the suite. Each test gets an
isolated in-memory SQLite database.
"""

from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

# Must be set before core.db.crypto caches the cipher.
os.environ.setdefault(
    "CAREERAGENT_ENCRYPTION_KEY", "FfZAVTPVTyMg6K_aTleTbukKgiOIjfhoWMcANeCTA28="
)

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from core.db import init_db, reset_engine


@pytest.fixture
def engine():
    """Fresh in-memory SQLite engine per test (shared connection)."""
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_db(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine):
    with Session(engine) as sess:
        yield sess


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    """Point the *global* engine at a throwaway SQLite file.

    For code that opens its own sessions (``core.facade``) rather than taking
    one, so it cannot use the in-memory ``session`` fixture above.
    """
    db = tmp_path / "careeragent.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db}")
    reset_engine()
    from core import facade

    facade.init_persistence()
    yield
    reset_engine()


@pytest.fixture
def disk_full():
    """Make writes fail part-way, as a full disk does, whatever code writes.

    The kernel accepts bytes up to the limit and refuses the rest, so a test
    sees a genuinely truncated file instead of a mocked exception (POSIX only).
    """
    resource = pytest.importorskip("resource")

    @contextmanager
    def limited(limit: int = 64 * 1024):
        previous = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, previous[1]))
        try:
            yield
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, previous)

    return limited


@pytest.fixture
def windows_file_locks(monkeypatch):
    """Refuse, as Windows does, to delete or move a temporary file still open.

    An emulation of the ordering rule only; it is not a Windows test run.
    Returns the temporary handles created, so a test can prove it saw one.
    """
    handles: list = []
    create = tempfile.NamedTemporaryFile

    def tracked(*args, **kwargs):
        handles.append(create(*args, **kwargs))
        return handles[-1]

    def locked(operation):
        def run(path, *args, **kwargs):
            if any(not h.closed and Path(h.name) == Path(path) for h in handles):
                raise PermissionError(13, "file is in use (WinError 32)", str(path))
            return operation(path, *args, **kwargs)

        return run

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", tracked)
    for name in ("unlink", "remove", "replace", "rename"):
        monkeypatch.setattr(os, name, locked(getattr(os, name)))
    return handles
