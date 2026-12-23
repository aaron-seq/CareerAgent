"""Text from postings, contacts and models is shown as written, not as Markdown."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from streamlit.testing.v1 import AppTest

from core import facade
from core.db import get_session
from core.db.repository import JobRepository
from core.llm import CloudLLMClient
from core.models import ContactCandidate, CVProfile, JobPosting
from core.presentation import plain
from core.storage import LocalStorage

APP = str(Path(__file__).resolve().parents[1] / "app.py")
MARKUP = "![x](https://example.com/x.png)"
JOB = JobPosting(
    title=f"Engineer {MARKUP}",
    company=f"Acme {MARKUP}",
    location=f"Berlin {MARKUP}",
    url="https://jobs.example.test/1",
    description=f"Python and SQL.\n# {MARKUP}",
    tech_stack=[f"Py{MARKUP}"],
)
CV = CVProfile(name="Sam Example", skills=["Python"], raw_text="Sam Example. Python.")


def _shown(app):
    """Everything Streamlit renders as Markdown, labels included."""
    kinds = ("markdown", "caption", "success", "info", "warning", "error")
    values = [item.value for kind in kinds for item in getattr(app, kind)]
    labels = [item.label for kind in ("expander", "button") for item in app.get(kind)]
    return [*values, *labels]


@pytest.fixture
def screen(temp_db, tmp_path):
    with get_session() as session:
        row = JobRepository(session).upsert(JOB, source="manual", source_id="1")
        session.flush()
        job_id = row.id
    application = facade.add_to_pipeline(job_id)["application_id"]
    facade.advance_application(application, "applied")

    def run(page, **state):
        app = AppTest.from_file(APP, default_timeout=30)
        for key, value in {
            "page": page,
            "storage": LocalStorage(str(tmp_path / "storage")),
            "cv_profile": CV,
            "selected_jobs": [JOB],
            **state,
        }.items():
            app.session_state[key] = value
        app.run()
        assert not app.exception
        return app

    return run


@pytest.mark.parametrize(
    "page, state",
    [
        ("pipeline", {}),
        ("discovery", {"search_results": [JOB]}),
        (
            "contacts",
            {
                "found_contacts": {
                    JOB.company: [ContactCandidate(name=f"Kim {MARKUP}", role=MARKUP)]
                }
            },
        ),
        ("draft", {}),
        ("export", {}),
        ("onboarding", {"flash": [("page", "success", f"Added {JOB.title}.")]}),
    ],
)
def test_a_posting_cannot_format_the_screen(screen, page, state):
    app = screen(page, **state)
    shown = _shown(app)
    assert not [value for value in shown if MARKUP in value]
    if page != "export":  # the digest preview is source text
        assert any("!\\[x\\]" in value for value in shown)


def test_a_drafted_letter_lists_gaps_as_written(screen):
    reply = {"letter": "I use Python every day.", "gaps": [f"Go {MARKUP}"]}
    app = screen(
        "draft",
        llm_client=CloudLLMClient(api_key="synthetic-key"),
        llm_provider="Groq (cloud, free tier)",
    )
    answer = {"choices": [{"message": {"content": json.dumps(reply)}}]}
    with patch(
        "core.llm.requests.post",
        return_value=Mock(status_code=200, json=Mock(return_value=answer)),
    ):
        next(b for b in app.button if b.label == "Draft cover letter").click().run()
    assert not app.exception
    assert not [value for value in _shown(app) if MARKUP in value]
    assert any("not evidenced" in value for value in _shown(app))


@pytest.mark.parametrize(
    ("title", "escaped"),
    [
        ("- Remote - Analyst", "\\- Remote - Analyst"),
        ("+ Lead", "\\+ Lead"),
        ("# 2 Manager", "\\# 2 Manager"),
        ("1. Lead", "1\\. Lead"),
        ("2) Lead", "2\\) Lead"),
    ],
)
def test_a_title_cannot_start_a_list_or_a_heading(title, escaped):
    assert plain(title) == escaped


def test_ordinary_titles_get_no_backslash():
    for title in ("Engineer - Remote", "3D Artist", "2.5D Artist", "C++ / C# Lead"):
        assert plain(title) == title


def test_the_same_job_in_two_places_can_be_told_apart(temp_db, tmp_path):
    places = ("US, CA, Santa Clara", "US, CA, San Francisco")
    for number, place in enumerate(places):
        job = JobPosting(
            title="Chip Engineer", company="Acme", location=place, description="Python"
        )
        with get_session() as session:
            row = JobRepository(session).upsert(
                job, source="manual", source_id=str(number)
            )
            session.flush()
            job_id = row.id
        facade.add_to_pipeline(job_id)
    app = AppTest.from_file(APP, default_timeout=30)
    app.session_state["page"] = "pipeline"
    app.session_state["storage"] = LocalStorage(str(tmp_path / "storage"))
    app.run()
    assert not app.exception
    options = app.selectbox(key="application_detail").options
    captions = [item.value for item in app.caption]
    for place in places:
        assert any(place in option for option in options)
        assert any("Acme" in value and place in value for value in captions)
