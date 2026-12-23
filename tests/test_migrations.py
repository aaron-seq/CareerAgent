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
from core.db.repository import JobRepository
from core.fetching import extract_jsonld_jobs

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
