"""Stored match scores stay tied to the CV, posting and method behind them (#73)."""

from __future__ import annotations

import json

import pytest

from core import facade
from core.db import get_session
from core.db.repository import JobRepository
from core.db.tables import JobPostingRow
from core.matching import HashingEmbedder, service
from core.models import CVProfile, Experience, JobPosting
from scripts import send_digest


def _cv(skill: str = "Python", **kwargs) -> CVProfile:
    return CVProfile(name="Synthetic Candidate", skills=[skill], **kwargs)


def _job(skill: str = "Python") -> JobPosting:
    return JobPosting(
        title="Engineer",
        company="Example",
        url="https://example.com/jobs/1",
        description=f"Build {skill} services.",
        tech_stack=[skill],
    )


def _stored() -> list[dict]:
    with get_session() as session:
        return [
            {"score": r.match_score, "explanation": r.match_explanation}
            for r in JobRepository(session).list()
        ]


def _assert_not_current(card: dict) -> None:
    """A stale card carries a reason and nothing that reads as a live match."""
    assert card["score_stale"] is True
    assert card["score_stale_reason"]
    assert card["score"] is None
    assert card["matched"] == card["missing"] == []


def test_score_is_current_only_for_the_cv_that_produced_it(temp_db):
    facade.persist_manual_job(_job())
    facade.refresh_matches(_cv("Python"))

    card = facade.top_jobs(cv=_cv("Python"))[0]
    assert card["score"] > 0
    assert card["matched"] == ["python"]
    assert card["score_stale"] is False
    assert card["score_stale_reason"] is None

    # Another session re-scores the shared rows for a different CV.
    facade.refresh_matches(_cv("Rust"))
    _assert_not_current(facade.top_jobs(cv=_cv("Python"))[0])
    assert facade.top_jobs(cv=_cv("Rust"))[0]["score_stale"] is False


def test_session_without_a_cv_never_shows_a_previous_profile_score(temp_db):
    facade.persist_manual_job(_job())
    facade.refresh_matches(_cv())
    card = facade.top_jobs()[0]
    _assert_not_current(card)
    assert card["title"] == "Engineer"  # browsing still works
    assert "%" not in facade.digest_markdown()


def test_changed_posting_invalidates_its_old_score(temp_db):
    facade.persist_manual_job(_job("Python"))
    facade.refresh_matches(_cv())
    facade.persist_manual_job(_job("Rust"))  # same URL, new content

    _assert_not_current(facade.top_jobs(cv=_cv())[0])
    assert "% match" not in facade.digest_markdown(cv=_cv())

    facade.refresh_matches(_cv())
    card = facade.top_jobs(cv=_cv())[0]
    assert card["score_stale"] is False
    assert card["missing"] == ["rust"]


@pytest.mark.parametrize(
    "change",
    [
        {"title": "Analyst"},
        {"company": "Other"},
        {"description": "Build Rust services."},
        {"requirements": ["Rust"]},
        {"nice_to_have": ["Rust"]},
        {"tech_stack": ["Rust"]},
    ],
    ids=lambda change: next(iter(change)),
)
def test_every_scored_field_is_part_of_the_job_fingerprint(change):
    changed = _job().model_copy(update=change)
    assert service.job_fingerprint(changed) != service.job_fingerprint(_job())


def test_reingesting_identical_content_keeps_the_score_current(temp_db):
    facade.persist_manual_job(_job())
    facade.refresh_matches(_cv())
    facade.persist_manual_job(_job())
    assert facade.top_jobs(cv=_cv())[0]["score_stale"] is False


@pytest.mark.parametrize(
    "explanation",
    [
        None,
        {"score": 91.0, "matched_keywords": ["python"], "missing_keywords": []},
        {"matched_keywords": ["python"], "provenance": None},
        {"matched_keywords": ["python"], "provenance": "unreadable"},
        ["unexpected"],
    ],
)
def test_legacy_or_malformed_rows_are_stale_until_rescored(temp_db, explanation):
    facade.persist_manual_job(_job())
    with get_session() as session:
        row = JobRepository(session).list()[0]
        row.match_score = 91.0
        row.match_explanation = explanation
        session.add(row)

    _assert_not_current(facade.top_jobs(cv=_cv())[0])
    facade.refresh_matches(_cv())
    assert facade.top_jobs(cv=_cv())[0]["score_stale"] is False


def test_never_scored_job_is_unscored_rather_than_stale(temp_db):
    facade.persist_manual_job(_job())
    card = facade.top_jobs(cv=_cv())[0]
    assert card["score"] is None
    assert card["score_stale"] is False
    assert card["score_stale_reason"] is None


def test_scoring_version_change_invalidates_and_rescores(temp_db, monkeypatch):
    facade.persist_manual_job(_job())
    facade.refresh_matches(_cv())
    monkeypatch.setattr(service, "SCORING_VERSION", service.SCORING_VERSION + 1)
    _assert_not_current(facade.top_jobs(cv=_cv())[0])
    facade.refresh_matches(_cv())
    assert facade.top_jobs(cv=_cv())[0]["score_stale"] is False


def test_failed_rescore_does_not_relabel_the_previous_score(temp_db, monkeypatch):
    facade.persist_manual_job(_job())
    facade.refresh_matches(_cv("Python"))
    before = _stored()

    def broken(*args, **kwargs):
        raise OSError("synthetic failure")

    monkeypatch.setattr(service, "score_job", broken)
    with pytest.raises(OSError):
        facade.refresh_matches(_cv("Rust"))
    assert _stored() == before
    _assert_not_current(facade.top_jobs(cv=_cv("Rust"))[0])


def test_stale_scores_neither_rank_nor_pass_a_minimum_score(temp_db):
    facade.persist_manual_job(_job("Python"))
    facade.refresh_matches(_cv())
    with get_session() as session:
        repo = JobRepository(session)
        old = repo.upsert(
            JobPosting(title="Outdated", company="Other", description="Old"),
            "manual",
            "2",
        )
        old.match_score = 99.0
        old.match_explanation = {"matched_keywords": ["python"]}
        session.add(old)

    assert [j["title"] for j in facade.top_jobs(cv=_cv())] == ["Engineer", "Outdated"]
    assert [j["title"] for j in facade.top_jobs(cv=_cv(), min_score=1)] == ["Engineer"]


def test_unchanged_jobs_are_not_scored_again(temp_db, monkeypatch):
    facade.persist_manual_job(_job())
    facade.refresh_matches(_cv())
    before = _stored()
    calls = []
    real = service.score_job

    def counting(cv, job, **kwargs):
        calls.append(job.title)
        return real(cv, job, **kwargs)

    monkeypatch.setattr(service, "score_job", counting)
    facade.refresh_matches(_cv())
    assert calls == []
    assert _stored() == before

    facade.persist_manual_job(JobPosting(title="Added", company="New"))
    facade.refresh_matches(_cv())
    assert calls == ["Added"]


def test_a_different_embedder_rescores_unchanged_jobs(session):
    class OtherEmbedder(HashingEmbedder):
        """Same shape, different method."""

    JobRepository(session).upsert(_job(), "manual", "1")
    service.ScoringService(session, HashingEmbedder()).score_all(_cv())
    service.ScoringService(session, OtherEmbedder()).score_all(_cv())
    row = JobRepository(session).list()[0]
    assert row.match_explanation["provenance"]["embedder"] == "OtherEmbedder"


def test_cv_fingerprint_tracks_content_not_identity_and_is_keyed(monkeypatch):
    cv = _cv(
        email="synthetic@example.com",
        raw_text="Synthetic raw resume",
        experiences=[Experience(title="Engineer", company="Example", duration="2y")],
    )
    key = service.cv_fingerprint(cv)
    contact_only = cv.model_copy(
        update={"name": "Other", "email": "o@example.com", "raw_text": "x"}
    )
    assert service.cv_fingerprint(contact_only) == key
    assert service.cv_fingerprint(CVProfile.model_validate(cv.model_dump())) == key
    assert service.cv_fingerprint(cv.model_copy(update={"skills": ["Rust"]})) != key

    # Without the local secret, a guessed CV cannot be confirmed from the value.
    from core.db import crypto

    monkeypatch.setattr(crypto, "_get_key", lambda: b"another-local-secret")
    assert service.cv_fingerprint(cv) != key


def test_provenance_stays_out_of_cards_digests_and_logs(temp_db, caplog):
    caplog.set_level("DEBUG")
    facade.persist_manual_job(_job())
    facade.refresh_matches(_cv())
    provenance = _stored()[0]["explanation"]["provenance"]
    assert set(provenance) == {"version", "cv", "job", "embedder", "scored_at"}
    exposed = json.dumps(facade.top_jobs(cv=_cv())) + facade.digest_markdown(cv=_cv())
    exposed += facade.digest_rss(cv=_cv()) + caplog.text
    assert provenance["cv"] not in exposed


# --------------------------------------------------------------------------- #
# Digests
# --------------------------------------------------------------------------- #


def test_digest_scores_only_current_matches_and_says_so(temp_db):
    facade.persist_manual_job(_job())
    facade.refresh_matches(_cv())
    current = facade.digest_markdown(cv=_cv())
    assert "% match" in current and "no current match score" not in current

    other = facade.digest_markdown(cv=_cv("Rust"))
    assert "Engineer" in other
    assert "% match" not in other
    assert "no current match score" in other
    assert "% match" in facade.digest_rss(cv=_cv())
    assert "% match" not in facade.digest_rss(cv=_cv("Rust"))


def test_newest_score_decides_the_cv_whatever_the_row_order():
    def row(cv=None, scored_at=None):
        provenance = {"provenance": {"cv": cv, "scored_at": scored_at}}
        return JobPostingRow(match_explanation=provenance if cv else None)

    old, new = row("old", "2026-01-01T00:00:00"), row("new", "2026-01-02T00:00:00")
    assert service.last_scored_cv([row(), old, new]) == "new"
    assert service.last_scored_cv([new, old, row()]) == "new"
    assert service.last_scored_cv([row()]) is service.last_scored_cv([]) is None


def test_headless_digest_uses_the_last_scored_cv_and_drops_outdated_scores(
    temp_db, capsys
):
    facade.persist_manual_job(_job())
    facade.refresh_matches(_cv())
    assert send_digest.main(["--dry-run"]) == 0
    assert "% match" in capsys.readouterr().out

    facade.persist_manual_job(_job("Rust"))
    assert send_digest.main(["--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert "Engineer" in printed and "% match" not in printed
