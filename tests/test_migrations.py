"""Alembic history: single head, and each data step round-trips on SQLite."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlmodel import Session

from alembic import command
from core import facade
from core.db import reset_engine
from core.db.repository import JobRepository
from core.fetching import extract_jsonld_jobs
from core.models import JobPosting
from core.normalize import compute_dedup_key

ROOT = Path(__file__).resolve().parents[1]


def _config(monkeypatch, db: Path) -> Config:
    # alembic/env.py reads DATABASE_URL at run time.
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db}")
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("path_separator", "os")
    return cfg


def _cv_columns(db: Path) -> set[str]:
    engine = create_engine(f"sqlite:///{db}")
    try:
        return {c["name"] for c in inspect(engine).get_columns("cv_profile")}
    finally:
        engine.dispose()


def test_history_has_a_single_head(monkeypatch, tmp_path):
    cfg = _config(monkeypatch, tmp_path / "m.db")
    assert len(ScriptDirectory.from_config(cfg).get_heads()) == 1


def test_candidate_payload_migration_round_trips(monkeypatch, tmp_path):
    db = tmp_path / "m.db"
    cfg = _config(monkeypatch, db)

    command.upgrade(cfg, "head")
    assert "candidate_payload" in _cv_columns(db)

    command.downgrade(cfg, "cbb284f817e8")
    columns = _cv_columns(db)
    assert "candidate_payload" not in columns
    assert {"payload", "email", "phone"} <= columns  # nothing else dropped

    command.upgrade(cfg, "head")
    assert "candidate_payload" in _cv_columns(db)


def _run(db: Path, sql: str, *params) -> list[tuple]:
    with closing(sqlite3.connect(db)) as conn, conn:
        return conn.execute(sql, params).fetchall()


def _add_job(db: Path, **values) -> None:
    row = {
        "title": "Engineer",
        "company_name": "Acme Corp",
        "remote": 0,
        "description": "",
        "fetched_at": "2026-07-01 09:00:00.000000",
        "dedup_key": "",
        "is_duplicate": 0,
        **values,
    }
    marks = ", ".join("?" for _ in row)
    _run(
        db,
        f"INSERT INTO job_posting ({', '.join(row)}) VALUES ({marks})",
        *row.values(),
    )


def test_jsonld_ids_are_scoped_and_an_unchanged_page_updates_its_row(
    monkeypatch, tmp_path
):
    db = tmp_path / "m.db"
    cfg = _config(monkeypatch, db)
    command.upgrade(cfg, "3c90c531157f")
    page = "https://www.example.com/jobs/1"
    key = "engineer|acme|"
    _add_job(db, id=1, source="jsonld", source_id="42", url=page, dedup_key=key)
    _add_job(db, id=2, source="jsonld", source_id="None", url=page, dedup_key=key)
    _add_job(
        db, id=3, source="jsonld", source_id="7", url="https://[bad", dedup_key=key
    )
    _add_job(db, id=4, source="lever", source_id="None", dedup_key=key)
    _add_job(db, id=5, source="lever", source_id="42", dedup_key=key)
    _add_job(db, id=6, source="jsonld", source_id=None, url="https://x.example/1")
    before = _run(db, "SELECT id, source_id FROM job_posting ORDER BY id")

    command.upgrade(cfg, "5d2f8a4c7b16")
    after = [
        (1, "example.com|acme|42"),
        (2, None),
        (3, "|acme|7"),
        (4, None),
        (5, "42"),
        (6, None),
    ]
    assert _run(db, "SELECT id, source_id FROM job_posting ORDER BY id") == after

    # Importing the unchanged page finds the stored rows, with and without an id.
    engine = create_engine(f"sqlite:///{db}")
    with Session(engine) as session:
        for identifier, expected in (({"value": "42"}, 1), ({"name": "Acme"}, 2)):
            posting = {
                "@type": "JobPosting",
                "title": "Engineer",
                "hiringOrganization": {"name": "Acme Corp"},
                "identifier": identifier,
            }
            (found,) = extract_jsonld_jobs(
                f'<script type="application/ld+json">{json.dumps(posting)}</script>',
                page_url=page,
            )
            row = JobRepository(session).upsert(
                found.job, found.source, found.source_id
            )
            assert row.id == expected
    engine.dispose()

    command.downgrade(cfg, "3c90c531157f")
    restored = [(i, None if sid == "None" else sid) for i, sid in before]
    assert _run(db, "SELECT id, source_id FROM job_posting ORDER BY id") == restored
    command.upgrade(cfg, "5d2f8a4c7b16")
    assert _run(db, "SELECT id, source_id FROM job_posting ORDER BY id") == after


def test_jsonld_downgrade_keeps_ids_that_would_collide(monkeypatch, tmp_path):
    db = tmp_path / "m.db"
    cfg = _config(monkeypatch, db)
    command.upgrade(cfg, "5d2f8a4c7b16")
    url = "https://example.com/1"
    for row_id, company in ((1, "Acme"), (2, "Globex")):
        scoped = f"example.com|{company.lower()}|42"
        _add_job(
            db,
            id=row_id,
            source="jsonld",
            source_id=scoped,
            url=url,
            company_name=company,
        )
    command.downgrade(cfg, "3c90c531157f")
    assert _run(db, "SELECT id, source_id FROM job_posting ORDER BY id") == [
        (1, "42"),
        (2, "example.com|globex|42"),
    ]


def test_jsonld_upgrade_leaves_an_id_that_another_row_already_has(
    monkeypatch, tmp_path
):
    """An older app, used after a downgrade, can bring both forms together."""
    db = tmp_path / "m.db"
    cfg = _config(monkeypatch, db)
    command.upgrade(cfg, "3c90c531157f")
    for row_id, source_id in ((1, "42"), (2, "example.com|acme|42")):
        _add_job(
            db,
            id=row_id,
            source="jsonld",
            source_id=source_id,
            url="https://example.com/1",
        )
    before = _run(db, "SELECT id, source_id FROM job_posting ORDER BY id")
    command.upgrade(cfg, "5d2f8a4c7b16")
    assert _run(db, "SELECT id, source_id FROM job_posting ORDER BY id") == before


def _add_application(db: Path, row_id: int, job_id: int | None, key: str, cv) -> None:
    now = "2026-07-01 09:00:00.000000"
    _run(
        db,
        "INSERT INTO application (id, job_id, job_dedup_key, cv_profile_id, status,"
        " notes, created_at, updated_at) VALUES (?, ?, ?, ?, 'APPLIED', 'mine', ?, ?)",
        *(row_id, job_id, key, cv, now, now),
    )


def _job_keys(db: Path) -> dict[int, tuple[str, str | None]]:
    rows = _run(db, "SELECT id, dedup_key, source_id FROM job_posting")
    return {row_id: (key, source_id) for row_id, key, source_id in rows}


def _application_keys(db: Path) -> dict[int, str]:
    return dict(_run(db, "SELECT id, job_dedup_key FROM application"))


def _database_before_full_places(db: Path, cfg: Config) -> None:
    command.upgrade(cfg, "5d2f8a4c7b16")
    key = "engineer|acme|remote"
    jobs: list[tuple] = [
        (1, "lever", "a1", "Remote - US", key),
        (2, "lever", "a2", "Remote (UK)", key),
        (3, "lever", "a3", "Remote", key),
        (4, "lever", "a4", "Berlin, Germany", "engineer|acme|berlin germany"),
        (5, "lever", "a5", None, "engineer|acme|"),
        # Pasted without a URL: the key was also the id, which is dropped. One of
        # them has a URL as its id, and one id only looks like a key.
        (6, "manual", key, "Remote - US", key),
        (7, "manual", "https://example.com/7", "Remote - US", key),
        (8, "lever", key, "Remote - UK", key),
        # Both are plain "remote" now.
        (
            9,
            "manual",
            "engineer|acme|work from",
            "Work from home",
            "engineer|acme|work from",
        ),
        (
            10,
            "manual",
            "engineer|acme|worldwide",
            "Worldwide",
            "engineer|acme|worldwide",
        ),
        # Only two words of a place were kept.
        (11, "lever", "a11", "US, CA, Santa Clara", "engineer|acme|us ca"),
        (12, "lever", "a12", "US, CA, San Francisco", "engineer|acme|us ca"),
    ]
    for row_id, source, source_id, location, dedup_key in jobs:
        _add_job(
            db,
            id=row_id,
            source=source,
            source_id=source_id,
            location=location,
            dedup_key=dedup_key,
        )
    _add_application(db, 1, 1, key, 1)
    _add_application(db, 2, 2, key, 2)
    _add_application(db, 3, 3, key, 3)
    _add_application(db, 4, 4, "engineer|acme|berlin germany", 1)
    _add_application(db, 5, 99, key, 4)  # its job is gone
    _add_application(db, 6, None, key, 5)
    # The job was retitled after this application, which kept its own key.
    _add_application(db, 7, 1, "developer|acme|remote", 8)
    # Without a CV the constraint does not apply, and all of them move.
    _add_application(db, 8, 1, key, None)
    _add_application(db, 9, 1, key, None)
    _add_application(db, 10, 9, "engineer|acme|work from", 6)
    _add_application(db, 11, 10, "engineer|acme|worldwide", 6)
    # Needs the key that application 13 has to give up first.
    _add_application(db, 12, 9, "engineer|acme|work from", 7)
    _add_application(db, 13, 1, key, 7)
    _add_application(db, 14, 11, "engineer|acme|us ca", 9)
    _add_application(db, 15, 99, "engineer|acme|us ca", 10)  # its job is gone


_JOB_KEYS = {
    1: ("engineer|acme|remote us", "a1"),
    2: ("engineer|acme|remote uk", "a2"),
    3: ("engineer|acme|remote", "a3"),
    4: ("engineer|acme|berlin germany", "a4"),
    5: ("engineer|acme|", "a5"),
    6: ("engineer|acme|remote us", None),
    7: ("engineer|acme|remote us", "https://example.com/7"),
    8: ("engineer|acme|remote uk", "engineer|acme|remote"),
    9: ("engineer|acme|remote", None),
    10: ("engineer|acme|remote", None),
    11: ("engineer|acme|us ca santa clara", "a11"),
    12: ("engineer|acme|us ca san francisco", "a12"),
}
_APPLICATION_KEYS = {
    1: "engineer|acme|remote us",
    2: "engineer|acme|remote uk",
    3: "engineer|acme|remote",
    4: "engineer|acme|berlin germany",
    5: "engineer|acme|remote",
    6: "engineer|acme|remote",
    7: "developer|acme|remote",
    8: "engineer|acme|remote us",
    9: "engineer|acme|remote us",
    10: "engineer|acme|remote",
    11: "engineer|acme|worldwide",
    12: "engineer|acme|remote",
    13: "engineer|acme|remote us",
    14: "engineer|acme|us ca santa clara",
    15: "engineer|acme|us ca",
}


def test_applications_follow_their_job_to_the_new_keys(monkeypatch, tmp_path):
    db = tmp_path / "m.db"
    cfg = _config(monkeypatch, db)
    _database_before_full_places(db, cfg)
    jobs, applications = _job_keys(db), _application_keys(db)
    untouched = (
        "SELECT id, job_id, cv_profile_id, status, notes, updated_at FROM application"
    )
    before = _run(db, untouched)

    command.upgrade(cfg, "8e41b7c03f9a")
    assert _job_keys(db) == _JOB_KEYS
    assert _application_keys(db) == _APPLICATION_KEYS
    assert _run(db, untouched) == before

    # Running it on data that already has the new keys changes nothing.
    command.stamp(cfg, "5d2f8a4c7b16")
    command.upgrade(cfg, "8e41b7c03f9a")
    assert (_job_keys(db), _application_keys(db)) == (_JOB_KEYS, _APPLICATION_KEYS)

    command.downgrade(cfg, "5d2f8a4c7b16")
    ids_dropped = {
        row_id: (key, None if source_id == key and row_id != 8 else source_id)
        for row_id, (key, source_id) in jobs.items()
    }
    assert (_job_keys(db), _application_keys(db)) == (ids_dropped, applications)


def test_region_key_downgrade_keeps_applications_that_would_collide(
    monkeypatch, tmp_path
):
    """One CV sent to the US and the UK role: the older key allows only one."""
    db = tmp_path / "m.db"
    cfg = _config(monkeypatch, db)
    command.upgrade(cfg, "8e41b7c03f9a")
    for row_id, region in ((1, "us"), (2, "uk")):
        key = f"engineer|acme|remote {region}"
        _add_job(
            db,
            id=row_id,
            source="manual",
            location=f"Remote - {region.upper()}",
            dedup_key=key,
        )
        _add_application(db, row_id, row_id, key, 1)

    command.downgrade(cfg, "5d2f8a4c7b16")
    old, kept = "engineer|acme|remote", "engineer|acme|remote uk"
    assert _job_keys(db) == {1: (old, None), 2: (old, None)}
    assert _application_keys(db) == {1: old, 2: kept}

    command.upgrade(cfg, "8e41b7c03f9a")
    assert _application_keys(db) == {1: "engineer|acme|remote us", 2: kept}


def test_region_key_migration_agrees_with_the_app(monkeypatch, tmp_path):
    """Its frozen copy must produce the keys this version looks up."""
    db = tmp_path / "m.db"
    cfg = _config(monkeypatch, db)
    command.upgrade(cfg, "5d2f8a4c7b16")
    locations = [
        *("Remote", "REMOTE – U.S.", "Remote in the United Kingdom", "Remote, IN"),
        *("Anywhere", "work from home (EU)", "Remote - Österreich", "東京 / Remote"),
        *("Remote: Canada and US only", "São Paulo", "San Francisco, CA, USA", ""),
        *("Remote - Great Britain", "Globally remote", "Hybrid, Remote-friendly"),
        *("東京", "大阪 Office", "Москва, Россия, 101000", "Αθήνα", "मुंबई"),
    ]
    for row_id, location in enumerate(locations, start=1):
        _add_job(db, id=row_id, source="x", location=location, title="C++ Développeur")

    names = [
        *(
            "C# Dev",
            "Ｃ＋＋エンジニア",
            "Инженер, Montréal",
            "Ω Ⱥ Ⅱ",
            "डेवलपर",
            "Dev 営業",
        ),
        *(
            "トヨタ Inc",
            "«Ромашка»",
            "The Co",
            "Acme 株式会社",
            "Société Générale",
            "🚀",
        ),
    ]
    for row_id, name in enumerate(names, start=101):
        _add_job(db, id=row_id, source="x", title=name, company_name=name)

    command.upgrade(cfg, "8e41b7c03f9a")
    assert {row_id: key for row_id, (key, _) in _job_keys(db).items()} == {
        row_id: compute_dedup_key("C++ Développeur", "Acme Corp", location)
        for row_id, location in enumerate(locations, start=1)
    } | {
        row_id: compute_dedup_key(name, name)
        for row_id, name in enumerate(names, start=101)
    }


def test_shared_keys_and_company_row_of_other_scripts_are_separated(
    monkeypatch, tmp_path
):
    db = tmp_path / "m.db"
    cfg = _config(monkeypatch, db)
    command.upgrade(cfg, "5d2f8a4c7b16")
    for company in (
        (1, "トヨタ", "", 1),
        (2, "Acme Inc", "acme", 1),
        (3, "The Co", "", 0),
    ):
        _run(
            db,
            "INSERT INTO company (id, name, normalized_name, blacklisted, created_at)"
            " VALUES (?, ?, ?, ?, '2026-07-01 09:00:00.000000')",
            *company,
        )
    jobs = [
        (1, "C++ Developer", "Acme Corp", "c developer|acme|"),
        (2, "C# Developer", "Acme Corp", "c developer|acme|"),
        (3, "営業", "トヨタ", "||"),
        (4, "開発", "ソニー", "||"),
        (5, "Développeur", "Acme Corp", "d veloppeur|acme|"),
    ]
    for row_id, title, company, key in jobs:
        _add_job(
            db,
            id=row_id,
            source="lever",
            source_id=str(row_id),
            title=title,
            company_name=company,
            company_id=1 if key == "||" else 2,
            dedup_key=key,
        )
        _add_application(db, row_id, row_id, key, row_id)
    names = "SELECT id, normalized_name FROM company ORDER BY id"
    old_names, old_keys = _run(db, names), _application_keys(db)

    command.upgrade(cfg, "8e41b7c03f9a")
    keys = {n: compute_dedup_key(title, company) for n, title, company, _ in jobs}
    assert len(set(keys.values())) == 5 and keys[5] == "d veloppeur|acme|"
    assert {row_id: key for row_id, (key, _) in _job_keys(db).items()} == keys
    assert _application_keys(db) == keys
    # The shared row becomes the row of the employer whose name it shows, so the
    # employer listed as hidden stays hidden and can be shown again.
    assert _run(db, names) == [(1, "トヨタ"), (2, "acme"), (3, "")]

    command.downgrade(cfg, "5d2f8a4c7b16")
    assert (_run(db, names), _application_keys(db)) == (old_names, old_keys)

    reset_engine()
    try:
        facade.init_persistence()
        with facade.get_session() as session:
            assert facade.link_companies(session) == 1  # only ソニー moves
        assert "ソニー" in {job["company"] for job in facade.top_jobs()}
        assert "トヨタ" not in {job["company"] for job in facade.top_jobs()}
        facade.unblacklist_company("トヨタ")
        assert facade.blacklisted_companies() == ["Acme Inc"]
    finally:
        reset_engine()


def test_stored_application_still_blocks_a_duplicate_after_the_app_upgrades(
    monkeypatch, tmp_path
):
    """The app start applies the migration; the user's history keeps working."""
    db = tmp_path / "m.db"
    _database_before_full_places(db, _config(monkeypatch, db))
    reset_engine()
    try:
        again = facade.add_to_pipeline(1, 1)
        assert (again["ok"], again["application_id"]) == (False, 1)
        assert facade.mark_applied(2, 2)["application_id"] == 2
        # The application to the US role no longer stands in for the UK one.
        assert facade.add_to_pipeline(2, 1)["ok"]
        # Nor does the one in Santa Clara for the one in San Francisco.
        again = facade.add_to_pipeline(11, 9)
        assert (again["ok"], again["application_id"]) == (False, 14)
        assert facade.add_to_pipeline(12, 9)["ok"]

        # Pasting a stored job again finds its row; another region is a new job.
        def paste(location: str) -> int:
            return facade.persist_manual_job(
                JobPosting(title="Engineer", company="Acme Corp", location=location)
            )

        assert paste("Remote - US") == 6
        assert paste("Work from home") == 9
        assert paste("Remote - UK") not in _JOB_KEYS
    finally:
        reset_engine()
