"""Pipeline job list through real Streamlit reruns: current scores and filters."""

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
from streamlit.testing.v1 import AppTest

from core import facade
from core.db import get_session
from core.db.repository import CompanyRepository, JobRepository
from core.ingestion import IngestionResult
from core.models import CVProfile, JobPosting
from core.storage import LocalStorage

APP = str(Path(__file__).resolve().parents[1] / "app.py")
PYTHON_CV = CVProfile(name="Synthetic Candidate", skills=["Python"])
RUST_CV = CVProfile(name="Another Candidate", skills=["Rust"])


def _job(title="Engineer", company="Example", description="Build Python services."):
    return JobPosting(title=title, company=company, description=description)


def _app(tmp_path, page="pipeline", **state):
    app = AppTest.from_file(APP, default_timeout=30)
    for key, value in {
        "page": page,
        "storage": LocalStorage(str(tmp_path / "storage")),
        **state,
    }.items():
        app.session_state[key] = value
    app.run()
    assert not app.exception
    return app


def _button(app, label):
    return next(button for button in app.button if button.label == label)


def _input(app, label):
    return next(field for field in app.text_input if field.label == label)


def _cards(app):
    """Labels of the job cards, for example ``[82%] Engineer - Example``."""
    return [e.label for e in app.expander if e.label.startswith("[")]


def _messages(app):
    kinds = ("success", "info", "warning", "error", "caption")
    return [item.value for kind in kinds for item in getattr(app, kind)]


def _banners(app):
    return [item.value for item in app.warning if "Re-score matches" in item.value]


# -- Scores belong to one CV and one posting (#73) --------------------------- #


def test_without_a_cv_another_profiles_score_is_not_shown(temp_db, tmp_path):
    facade.persist_manual_job(_job())
    facade.refresh_matches(PYTHON_CV)
    app = _app(tmp_path)
    assert _cards(app) == ["[unscored] Engineer - Example"]
    assert not any("Matched" in message for message in _messages(app))
    assert len([m for m in _messages(app) if "No CV is active" in m]) == 1
    assert not _banners(app)


def test_a_rescore_in_another_session_is_reported_and_can_be_undone(temp_db, tmp_path):
    facade.persist_manual_job(_job())
    facade.persist_manual_job(_job("Analyst"))
    facade.refresh_matches(PYTHON_CV)
    app = _app(tmp_path, cv_profile=PYTHON_CV)
    current = _cards(app)
    assert all("%" in card for card in current) and not _banners(app)

    facade.refresh_matches(RUST_CV)
    app.run()
    assert all(card.startswith("[needs re-score]") for card in _cards(app))
    assert not any("Matched" in message for message in _messages(app))
    assert not any("Missing" in message for message in _messages(app))
    [banner] = _banners(app)
    assert "2 jobs" in banner

    _button(app, "Re-score matches").click().run()
    assert not app.exception
    assert _cards(app) == current
    assert not _banners(app)


def test_a_changed_posting_says_why_its_score_is_gone(temp_db, tmp_path):
    job_id = facade.persist_manual_job(_job())
    facade.refresh_matches(PYTHON_CV)
    with get_session() as session:
        row = JobRepository(session).get(job_id)
        row.description = "Build Rust services."
        session.add(row)
    app = _app(tmp_path, cv_profile=PYTHON_CV)
    assert _cards(app) == ["[needs re-score] Engineer - Example"]
    assert any("posting changed" in message for message in _messages(app))
    assert "1 job " in _banners(app)[0]


def test_a_failed_rescore_keeps_old_scores_hidden(temp_db, tmp_path, monkeypatch):
    facade.persist_manual_job(_job())
    facade.refresh_matches(RUST_CV)
    app = _app(tmp_path, cv_profile=PYTHON_CV)
    monkeypatch.setattr(facade, "refresh_matches", Mock(side_effect=OSError("raw")))
    _button(app, "Re-score matches").click().run()
    assert not app.exception
    assert any("could not be refreshed" in item.value for item in app.error)
    assert _cards(app) == ["[needs re-score] Engineer - Example"]
    assert len(_banners(app)) == 1


def test_a_minimum_score_says_that_it_hides_outdated_jobs(temp_db, tmp_path):
    facade.persist_manual_job(_job())
    facade.refresh_matches(RUST_CV)
    app = _app(tmp_path, cv_profile=PYTHON_CV)
    app.slider(key="filter_min_score").set_value(10).run()
    assert _cards(app) == []
    [banner] = _banners(app)
    assert "hidden" in banner


def test_a_restored_session_warns_only_about_scores_that_are_outdated(
    temp_db, tmp_path
):
    """The scores are now checked, so the old blanket warning is not needed."""
    facade.persist_manual_job(_job())
    facade.persist_cv(RUST_CV)
    cv_id = facade.persist_cv(PYTHON_CV)
    storage = LocalStorage(str(tmp_path / "storage"))
    facade.save_workspace(storage, {"cv_id": cv_id, "page": "pipeline"})
    for scored_for, banners in ((PYTHON_CV, 0), (RUST_CV, 1)):
        facade.refresh_matches(scored_for)
        app = AppTest.from_file(APP, default_timeout=30)
        app.session_state["storage"] = storage
        app.run()
        assert not app.exception
        assert app.session_state["cv_profile"] == PYTHON_CV
        assert len(_banners(app)) == banners


def test_a_job_without_known_skills_explains_its_score(temp_db, tmp_path):
    facade.persist_manual_job(_job(description="A friendly place to work."))
    facade.refresh_matches(PYTHON_CV)
    note = facade.top_jobs(cv=PYTHON_CV)[0]["match_note"]
    assert note
    assert note in _messages(_app(tmp_path, cv_profile=PYTHON_CV))


@pytest.mark.parametrize(("cv", "quoted"), [(PYTHON_CV, True), (RUST_CV, False)])
def test_the_digest_quotes_only_scores_of_the_active_cv(temp_db, tmp_path, cv, quoted):
    facade.persist_manual_job(_job())
    facade.refresh_matches(PYTHON_CV)
    app = _app(tmp_path, "export", cv_profile=cv)
    text = " ".join(item.value for item in app.code)
    assert "Engineer" in text
    assert ("% match" in text) is quoted


def test_the_digest_feed_uses_the_active_cv(temp_db, tmp_path, monkeypatch):
    feed = Mock(return_value="<rss/>")
    monkeypatch.setattr(facade, "digest_rss", feed)
    _app(tmp_path, "export", cv_profile=PYTHON_CV)
    assert feed.call_args.kwargs["cv"] == PYTHON_CV


# -- Filters before the limit (#74) ----------------------------------------- #


def _many_jobs(count=30):
    """Newest first: ``Engineer 0`` is today, the last one is the oldest."""
    today = datetime(2026, 1, 31, tzinfo=UTC)
    with get_session() as session:
        repository = JobRepository(session)
        for index in range(count):
            row = repository.upsert(
                JobPosting(
                    title=f"Engineer {index}",
                    company="Example",
                    location="Zürich" if index == count - 1 else "Oslo",
                    description="Build services.",
                ),
                source="remotive" if index == count - 1 else "arbeitnow",
                source_id=str(index),
            )
            row.date_posted = today - timedelta(days=index)
            session.add(row)


def test_every_job_can_be_reached_and_the_total_is_shown(temp_db, tmp_path):
    _many_jobs()
    app = _app(tmp_path)  # browsing needs no CV
    assert len(_cards(app)) == 25
    assert "Showing 25 of 30 matching jobs (30 saved)" in _messages(app)
    _button(app, "Show more").click().run()
    assert len(_cards(app)) == 30
    assert "Showing 30 of 30 matching jobs (30 saved)" in _messages(app)
    assert not any(button.label == "Show more" for button in app.button)


@pytest.mark.parametrize(
    ("label", "value"),
    [("Search text", "29 ENGINEER"), ("Location", "zurich"), ("Source", "remotive")],
)
def test_filters_reach_jobs_beyond_the_first_page(temp_db, tmp_path, label, value):
    _many_jobs()
    app = _app(tmp_path)
    if label == "Source":
        box = next(box for box in app.selectbox if box.label == label)
        assert box.options == ["Any source", "Arbeitnow", "Remotive"]
        box.set_value(value).run()
    else:
        _input(app, label).set_value(value).run()
    assert _cards(app) == ["[unscored] Engineer 29 - Example"]
    assert "Showing 1 of 1 matching job (30 saved)" in _messages(app)

    _button(app, "Clear filters").click().run()
    assert not app.exception
    assert len(_cards(app)) == 25
    assert _input(app, "Search text").value == _input(app, "Location").value == ""
    assert not any(button.label == "Clear filters" for button in app.button)


def test_clear_filters_returns_to_the_first_page(temp_db, tmp_path):
    _many_jobs()
    app = _app(tmp_path)
    _input(app, "Search text").set_value("engineer").run()
    _button(app, "Show more").click().run()
    assert len(_cards(app)) == 30
    _button(app, "Clear filters").click().run()
    assert len(_cards(app)) == 25


def test_filters_start_empty_whatever_the_saved_preferences_are(temp_db, tmp_path):
    _many_jobs(2)
    app = _app(
        tmp_path,
        preferences={"target_roles": ["Nurse"], "target_locations": ["Lagos"]},
    )
    assert _input(app, "Search text").value == _input(app, "Location").value == ""
    assert len(_cards(app)) == 2


def test_filters_stay_when_you_visit_another_page(temp_db, tmp_path):
    _many_jobs(3)
    app = _app(tmp_path)
    _input(app, "Location").set_value("Zürich").run()
    app.button(key="nav_export").click().run()
    app.button(key="nav_pipeline").click().run()
    assert not app.exception
    assert _input(app, "Location").value == "Zürich"
    assert len(_cards(app)) == 1


def test_nothing_saved_no_match_and_failure_read_differently(
    temp_db, tmp_path, monkeypatch
):
    app = _app(tmp_path)
    assert any("No jobs saved yet" in message for message in _messages(app))
    assert not any("matches these filters" in message for message in _messages(app))

    _many_jobs(2)
    _input(app, "Search text").set_value("astronaut").run()
    assert any("No saved job matches these filters" in m for m in _messages(app))
    assert not any("No jobs saved yet" in message for message in _messages(app))
    assert _button(app, "Clear filters")

    monkeypatch.setattr(facade, "search_jobs", Mock(side_effect=OSError("raw detail")))
    app.run()
    assert not app.exception
    assert any("could not be loaded" in item.value for item in app.error)
    assert not any("No saved job" in message for message in _messages(app))
    assert not any("raw detail" in message for message in _messages(app))
    assert _input(app, "Search text").value == "astronaut"


# -- Importing and scoring are separate results ----------------------------- #


def _import_from_careers_page(app):
    _input(app, "Careers page or job board URL").set_value("https://jobs.example.test")
    _button(app, "Discover jobs").click().run()


def _import_from_job_board(app):
    app.radio(key="discovery_mode").set_value("Job boards (API)").run()
    _button(app, "Search job boards").click().run()


def _import_by_board_name(app):
    _input(app, "Board slug").set_value("example").run()
    _button(app, "Ingest").click().run()


@pytest.mark.parametrize(
    ("page", "run_import"),
    [
        ("discovery", _import_from_careers_page),
        ("discovery", _import_from_job_board),
        ("pipeline", _import_by_board_name),
    ],
)
def test_a_scoring_failure_does_not_hide_a_successful_import(
    temp_db, tmp_path, monkeypatch, page, run_import
):
    warning = "Partial import: continue with offset 250."
    result = IngestionResult("board", fetched=250, upserted=250, warnings=[warning])
    found = {"stored": 250, "method": "jsonld", "errors": [], "warnings": [warning]}
    monkeypatch.setattr(facade, "ingest_ats", Mock(return_value=result))
    monkeypatch.setattr(facade, "ingest_aggregator", Mock(return_value=result))
    monkeypatch.setattr(facade, "discover_from_url", Mock(return_value=found))
    monkeypatch.setattr(facade, "refresh_matches", Mock(side_effect=OSError("raw")))
    app = _app(tmp_path, page, cv_profile=PYTHON_CV)
    run_import(app)
    assert not app.exception
    assert any("Saved 250 jobs to Pipeline." in item.value for item in app.success)
    assert not app.error
    warnings = [item.value for item in app.warning]
    assert warning in warnings
    [scoring] = [item for item in warnings if "could not be updated" in item]
    assert "Re-score matches" in scoring and "jobs are saved" in scoring

    # It stays until scoring works, wherever the person goes next.
    app.button(key="nav_export").click().run()
    assert any("could not be updated" in item.value for item in app.warning)


def test_a_pasted_job_that_was_saved_but_not_scored_says_which(
    temp_db, tmp_path, monkeypatch
):
    monkeypatch.setattr(facade, "refresh_matches", Mock(side_effect=OSError("raw")))
    app = _app(tmp_path, "discovery", cv_profile=PYTHON_CV)
    app.radio(key="discovery_mode").set_value("Paste Job Description").run()
    next(a for a in app.text_area if a.label == "Paste Job Description").set_value("x")
    _input(app, "Job Title").set_value("Engineer")
    _input(app, "Company Name").set_value("Example")
    _button(app, "Add Job").click().run()
    assert not app.exception
    assert any("Added Engineer at Example" in item.value for item in app.success)
    [warning] = [item.value for item in app.warning]
    assert "could not be updated" in warning
    assert facade.search_jobs()["available"] == 1


# -- Adding to the pipeline ------------------------------------------------- #


@pytest.mark.parametrize("with_cv", [True, False])
def test_a_job_that_is_already_tracked_says_where_to_find_it(
    temp_db, tmp_path, with_cv
):
    job_id = facade.persist_manual_job(_job())
    cv_id = facade.persist_cv(PYTHON_CV) if with_cv else None
    app_id = facade.add_to_pipeline(job_id, cv_id)["application_id"]
    facade.advance_application(app_id, "applied")
    state = {"cv_profile": PYTHON_CV, "cv_id": cv_id} if with_cv else {}
    app = _app(tmp_path, **state)
    app.button(key=f"track_{job_id}").click().run()
    assert not app.exception
    [warning] = [item.value for item in app.warning if "track" in item.value]
    assert f"#{app_id}" in warning and "applied" in warning
    assert "Application detail" in warning
    assert ("with this CV" in warning) is with_cv
    assert "duplicate:" not in warning


def test_a_blocked_company_is_explained(temp_db, tmp_path):
    job_id = facade.persist_manual_job(_job())
    app = _app(tmp_path)
    facade.blacklist_company("Example")  # in another window; this page is older
    app.button(key=f"track_{job_id}").click().run()
    assert not app.exception
    [warning] = [item.value for item in app.warning]
    assert "blocked" in warning and "blacklisted:" not in warning


def test_an_application_that_was_not_stored_is_not_confirmed(
    temp_db, tmp_path, monkeypatch
):
    job_id = facade.persist_manual_job(_job())
    app = _app(tmp_path)
    monkeypatch.setattr(facade, "add_to_pipeline", Mock(side_effect=OSError("raw")))
    app.button(key=f"track_{job_id}").click().run()
    assert not app.exception
    [warning] = [item.value for item in app.warning]
    assert "not added" in warning and "database" in warning
    assert not any("Added" in item.value for item in app.success)


# -- What a job card says --------------------------------------------------- #


def _job_with_facts(company=None, **facts):
    """A stored job with the facts a job board or enrichment would add."""
    job_id = facade.persist_manual_job(_job())
    with get_session() as session:
        row = JobRepository(session).get(job_id)
        if company:
            employer = CompanyRepository(session).get_or_create("Example", **company)
            row.company_id = employer.id
        for name, value in facts.items():
            setattr(row, name, value)
        session.add(row)


@pytest.mark.parametrize(
    "facts,shown",
    [
        ({"salary_min": 90000, "salary_max": 110000}, "£90k–110k"),
        ({"salary_min": None, "salary_max": 110000}, "up to £110k"),
    ],
)
def test_a_job_card_shows_the_whole_salary(temp_db, tmp_path, facts, shown):
    """The card named only a minimum, without its currency."""
    _job_with_facts(
        **facts,
        salary_currency="GBP",
        location="London",
        remote=True,
        company={"sponsors_visa": True},
    )
    app = _app(tmp_path)
    [line] = [item.value for item in app.markdown if "London" in item.value]
    assert line == f"Remote · London · {shown} · Visa sponsor"


def test_a_job_card_warns_about_each_risk(temp_db, tmp_path):
    _job_with_facts(ghost_score=0.8, company={"had_layoffs": True})
    app = _app(tmp_path)
    warnings = [item.value for item in app.warning]
    assert len([w for w in warnings if "ghost job" in w]) == 1
    assert len([w for w in warnings if "layoffs" in w]) == 1
    assert not any("layoffs" in item.value for item in app.caption)


def test_no_follow_ups_due_is_a_note_not_a_success(temp_db, tmp_path):
    app = _app(tmp_path)
    assert any("No follow-ups due" in item.value for item in app.caption)
    assert not any("No follow-ups due" in item.value for item in app.success)
