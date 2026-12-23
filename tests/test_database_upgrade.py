"""App start brings a real SQLite file to the current schema, or refuses safely.

Older builds created their database with ``create_all`` and never recorded an
Alembic revision. Those files are imitated here by migrating to a historical
revision and dropping ``alembic_version``.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool
from sqlmodel import create_engine

from alembic import command
from core import facade
from core.db import init_db, reset_engine
from core.db.crypto import EncryptedString
from core.models import CVProfile

ROOT = Path(__file__).resolve().parents[1]
REVISIONS = [
    "be8b1a8784fd",
    "cbb284f817e8",
    "3f1c2a9d7e45",
    "3c90c531157f",
    "5d2f8a4c7b16",
]


def _config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("path_separator", "os")
    return cfg


def _head() -> str:
    head = ScriptDirectory.from_config(_config()).get_current_head()
    assert head is not None
    return head


@pytest.fixture
def db(tmp_path, monkeypatch):
    """Path of the database the app will open; the file does not exist yet."""
    path = tmp_path / "careeragent.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{path}")
    reset_engine()
    yield path
    reset_engine()


def _query(path: Path, sql: str, *params) -> list[tuple]:
    with closing(sqlite3.connect(path)) as conn, conn:
        return conn.execute(sql, params).fetchall()


def _dump(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as conn:
        return list(conn.iterdump())


def _backups(path: Path) -> list[Path]:
    return sorted(p for p in path.parent.iterdir() if ".backup-" in p.name)


def _revision(path: Path) -> list[tuple]:
    return _query(path, "SELECT version_num FROM alembic_version")


def _populate(path: Path) -> None:
    """Synthetic rows using only columns that every revision has."""
    payload = EncryptedString().process_bind_param(
        CVProfile(name="Ada Example", raw_text="synthetic resume").model_dump_json(),
        None,
    )
    now = "2026-07-01 09:00:00.000000"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "INSERT INTO company (id, name, normalized_name, had_layoffs, blacklisted,"
            " created_at) VALUES (1, 'Acme Inc', 'acme', 0, 1, ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO job_posting (id, source, source_id, title, company_name,"
            " company_id, location, remote, description, fetched_at, dedup_key,"
            " is_duplicate) VALUES (7, 'lever', 'a1', 'Engineer', 'Acme Inc', 1,"
            " 'Berlin', 0, 'Synthetic', ?, 'engineer|acme|berlin', 0)",
            (now,),
        )
        conn.execute(
            "INSERT INTO cv_profile (id, name, payload, created_at)"
            " VALUES (3, 'Ada Example', ?, ?)",
            (payload, now),
        )
        conn.execute(
            "INSERT INTO application (id, job_id, job_dedup_key, cv_profile_id,"
            " status, applied_at, created_at, updated_at) VALUES"
            " (5, 7, 'engineer|acme|berlin', 3, 'APPLIED', ?, ?, ?)",
            (now, now, now),
        )


def _old_database(path: Path, revision: str, *, stamped: bool = False) -> None:
    command.upgrade(_config(), revision)
    _populate(path)
    if not stamped:
        _query(path, "DROP TABLE alembic_version")


def test_new_database_is_created_at_head(db):
    facade.init_persistence()
    assert _revision(db) == [(_head(),)]
    assert _backups(db) == []
    command.check(_config())  # the created schema matches the models


@pytest.mark.parametrize("stamped", [False, True])
@pytest.mark.parametrize("revision", REVISIONS)
def test_existing_database_is_upgraded_with_its_rows(db, revision, stamped):
    _old_database(db, revision, stamped=stamped)
    before = _dump(db)

    facade.init_persistence()

    assert _revision(db) == [(_head(),)]
    command.check(_config())
    assert _query(db, "SELECT name, blacklisted FROM company") == [("Acme Inc", 1)]
    assert _query(db, "SELECT id, source_id, company_id, title FROM job_posting") == [
        (7, "a1", 1, "Engineer")
    ]
    assert _query(db, "SELECT id, job_id, cv_profile_id FROM application") == [
        (5, 7, 3)
    ]
    # The encrypted payload is still readable with the same key, through the app.
    cv = facade.load_cv(3)
    assert cv is not None and cv.raw_text == "synthetic resume"
    assert facade.pipeline_board()["applied"][0]["application_id"] == 5

    if revision == _head():
        assert _backups(db) == []
    else:
        (backup,) = _backups(db)
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600
        assert backup.suffix == ".db"  # covered by .gitignore and .dockerignore
        assert _query(backup, "SELECT title FROM job_posting") == [("Engineer",)]
        restored = [line for line in _dump(backup) if "alembic_version" not in line]
        assert restored == [line for line in before if "alembic_version" not in line]


def test_second_start_does_nothing(db):
    _old_database(db, "cbb284f817e8")
    facade.init_persistence()
    settled, backups = db.read_bytes(), _backups(db)
    reset_engine()  # a new process: nothing cached
    facade.init_persistence()
    assert db.read_bytes() == settled
    assert _backups(db) == backups


def test_schema_is_checked_once_per_engine(db, tmp_path, monkeypatch):
    from core.db import upgrade

    calls = []
    real = upgrade.bring_to_head
    monkeypatch.setattr(
        upgrade, "bring_to_head", lambda *a: (calls.append(a), real(*a))[1]
    )
    for _ in range(3):
        facade.init_persistence()
    assert len(calls) == 1

    other = tmp_path / "other.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{other}")
    reset_engine()
    facade.init_persistence()
    assert len(calls) == 2
    assert _revision(other) == [(_head(),)]


def test_leftover_empty_version_table_counts_as_unrecorded(db):
    """What a failed ``alembic upgrade head`` leaves behind on an old file."""
    _old_database(db, "3f1c2a9d7e45", stamped=True)
    _query(db, "DELETE FROM alembic_version")
    facade.init_persistence()
    assert _revision(db) == [(_head(),)]
    assert facade.load_cv(3) is not None


@pytest.mark.parametrize(
    "damage",
    [
        "ALTER TABLE company ADD COLUMN mystery TEXT",
        "DROP TABLE suppression",
    ],
)
def test_unrecognized_schema_is_left_alone(db, damage):
    from core.db.upgrade import DatabaseUpgradeError

    _old_database(db, "3f1c2a9d7e45")
    _query(db, damage)
    before = _dump(db)
    for _ in range(2):  # refusing is not cached as success
        with pytest.raises(DatabaseUpgradeError, match="left unchanged"):
            facade.init_persistence()
    assert _dump(db) == before
    assert _backups(db) == []


def test_newer_database_is_refused(db):
    from core.db.upgrade import DatabaseUpgradeError

    _old_database(db, "3c90c531157f", stamped=True)
    _query(db, "UPDATE alembic_version SET version_num = 'ffffffffffff'")
    before = _dump(db)
    with pytest.raises(DatabaseUpgradeError, match="newer version"):
        facade.init_persistence()
    assert _dump(db) == before


def test_failed_upgrade_leaves_the_original_usable(db, monkeypatch):
    from core.db import upgrade

    _old_database(db, "be8b1a8784fd")
    before = _dump(db)
    real = command.upgrade

    def breaks_halfway(cfg, revision):
        real(cfg, "3f1c2a9d7e45")
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(command, "upgrade", breaks_halfway)
    for _ in range(2):
        with pytest.raises(upgrade.DatabaseUpgradeError, match="left unchanged"):
            facade.init_persistence()
    assert _dump(db) == before
    assert _backups(db) == []  # an identical copy per failed start would pile up

    monkeypatch.undo()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db}")
    facade.init_persistence()
    assert _revision(db) == [(_head(),)]


def test_failed_commit_is_reported_and_leaves_no_copy(db, monkeypatch):
    """A disk can also fill up in the last step, when SQLite writes its pages."""
    from sqlalchemy.engine import Connection
    from sqlalchemy.exc import OperationalError

    from core.db import upgrade

    _old_database(db, "be8b1a8784fd")
    before = _dump(db)
    real = command.upgrade

    def disk_full(_connection):
        raise OperationalError("COMMIT", None, Exception("database or disk is full"))

    def upgrade_then_fill_the_disk(cfg, revision):
        real(cfg, revision)
        monkeypatch.setattr(Connection, "commit", disk_full)

    monkeypatch.setattr(command, "upgrade", upgrade_then_fill_the_disk)
    with pytest.raises(upgrade.DatabaseUpgradeError, match="disk is full"):
        facade.init_persistence()
    assert _dump(db) == before
    assert _backups(db) == []


def test_failed_upgrade_does_not_quote_saved_values(db, monkeypatch):
    """People paste this message into public bug reports."""
    from core.db import upgrade

    _old_database(db, "be8b1a8784fd")

    def breaks_on_a_row(cfg, revision):
        cfg.attributes["connection"].execute(
            text("INSERT INTO company (id, name) VALUES (1, :name)"),
            {"name": "Private Employer"},
        )

    monkeypatch.setattr(command, "upgrade", breaks_on_a_row)
    with pytest.raises(upgrade.DatabaseUpgradeError, match="IntegrityError") as error:
        facade.init_persistence()
    assert "Private Employer" not in str(error.value)


def test_backup_never_overwrites_an_earlier_one(db):
    _old_database(db, "cbb284f817e8")
    taken = db.with_name("careeragent.backup-cbb284f817e8.db")
    taken.write_text("someone's earlier backup")
    facade.init_persistence()
    assert taken.read_text() == "someone's earlier backup"
    (new,) = set(_backups(db)) - {taken}
    assert _query(new, "SELECT id FROM job_posting") == [(7,)]


def test_backup_includes_content_still_in_the_wal(db):
    _old_database(db, "cbb284f817e8")
    with closing(sqlite3.connect(db)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        with writer:
            writer.execute("UPDATE job_posting SET title = 'Only in the WAL'")
        facade.init_persistence()
    (backup,) = _backups(db)
    assert _query(backup, "SELECT title FROM job_posting") == [("Only in the WAL",)]


def test_simultaneous_starts_upgrade_once(db):
    """Threads stand in for Streamlit sessions, each with its own engine."""
    _old_database(db, "be8b1a8784fd")
    engines = [create_engine(f"sqlite:///{db}") for _ in range(6)]
    with ThreadPoolExecutor(len(engines)) as pool:
        list(pool.map(init_db, engines))
    for engine in engines:
        engine.dispose()
    assert _revision(db) == [(_head(),)]
    assert len(_backups(db)) == 1
    assert _query(db, "SELECT id FROM application") == [(5,)]


def test_simultaneous_processes_upgrade_once(db):
    _old_database(db, "be8b1a8784fd")
    code = "from core.db import init_db; init_db()"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db}"}
    running = [
        subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env)
        for _ in range(3)
    ]
    assert [process.wait(timeout=60) for process in running] == [0, 0, 0]
    assert _revision(db) == [(_head(),)]
    assert len(_backups(db)) == 1


def test_in_memory_database_needs_no_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", poolclass=StaticPool)
    init_db(engine)
    init_db(engine)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM company").scalar() == 0
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------- #
# The alembic command line
# --------------------------------------------------------------------------- #


def _alembic(*args: str, url: str | None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    if url is not None:
        env["DATABASE_URL"] = url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("revision", REVISIONS)
def test_command_line_upgrades_an_app_created_database(db, revision):
    _old_database(db, revision)
    result = _alembic("upgrade", "head", url=f"sqlite:///{db}")
    assert result.returncode == 0, result.stderr
    assert _revision(db) == [(_head(),)]
    assert _query(db, "SELECT id FROM application") == [(5,)]


def test_interrupted_command_line_upgrade_changes_nothing(db):
    """Otherwise a half-copied table makes every later upgrade fail."""
    _old_database(db, "be8b1a8784fd", stamped=True)
    before = _dump(db)

    def interrupt(_connection, _cursor, statement, *_):
        if statement.startswith("ALTER TABLE _alembic_tmp_job_posting"):
            raise KeyboardInterrupt

    event.listen(Engine, "before_cursor_execute", interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            command.upgrade(_config(), "head")
    finally:
        event.remove(Engine, "before_cursor_execute", interrupt)
    assert _dump(db) == before
    facade.init_persistence()
    assert _revision(db) == [(_head(),)]


def test_command_line_explains_an_unrecognized_schema(db):
    _old_database(db, "3f1c2a9d7e45")
    _query(db, "ALTER TABLE company ADD COLUMN mystery TEXT")
    before = _dump(db)
    result = _alembic("upgrade", "head", url=f"sqlite:///{db}")
    assert result.returncode != 0
    assert "left unchanged" in result.stderr
    assert _dump(db) == before
    # Reading the revision stays a read, and a manual stamp remains possible.
    assert _alembic("current", url=f"sqlite:///{db}").returncode == 0
    assert _dump(db) == before
    assert _alembic("stamp", "3f1c2a9d7e45", url=f"sqlite:///{db}").returncode == 0
    assert _revision(db) == [("3f1c2a9d7e45",)]


def test_command_line_reads_database_url_from_dotenv(tmp_path):
    """The app loads ``.env``; Alembic must not report success on another file."""
    target = tmp_path / "from_dotenv.db"
    copy = tmp_path / "checkout"
    copy.mkdir()
    for name in ("alembic", "core", "alembic.ini"):
        (copy / name).symlink_to(ROOT / name)
    (copy / ".env").write_text(f'DATABASE_URL="sqlite:///{target}"\n')
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    command_line = [sys.executable, "-m", "alembic", "upgrade", "head"]
    subprocess.run(command_line, cwd=copy, env=env, check=True, timeout=60)
    assert _revision(target) == [(_head(),)]
    assert not (copy / "careeragent.db").exists()

    # As in the app, a variable that is already set wins over the file.
    other = tmp_path / "from_environment.db"
    env["DATABASE_URL"] = f"sqlite:///{other}"
    subprocess.run(command_line, cwd=copy, env=env, check=True, timeout=60)
    assert _revision(other) == [(_head(),)]
