"""First-use findings (issue #77) through real Streamlit reruns, no AI or network."""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from core import facade
from core.db import get_session, reset_engine
from core.models import (
    ContactCandidate,
    CVProfile,
    EmailDraft,
    JobPosting,
    PersonalizationPlan,
)
from core.storage import LocalStorage

APP = str(Path(__file__).resolve().parents[1] / "app.py")
JOB = JobPosting(title="Engineer", company="Alpha")


def _app(tmp_path, page="onboarding", **state):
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


def _find(app, kind, label):
    return next(item for item in getattr(app, kind) if item.label == label)


def _click(app, label):
    _find(app, "button", label).click().run()
    assert not app.exception


def _go(app, page):
    app.button(key=f"nav_{page}").click().run()
    assert not app.exception


def _messages(app):
    kinds = ("success", "info", "warning", "error", "caption")
    return [item.value for kind in kinds for item in getattr(app, kind)]


def _says(app, text):
    return any(text in message for message in _messages(app))


# -- Restored-session notice ------------------------------------------------ #


def _saved_session(tmp_path, names):
    for name in names:
        cv_id = facade.persist_cv(CVProfile(name=name, skills=["Python"]))
    storage = LocalStorage(str(tmp_path / "storage"))
    facade.save_workspace(storage, {"cv_id": cv_id, "page": "pipeline"})
    app = AppTest.from_file(APP, default_timeout=30)
    app.session_state["storage"] = storage
    app.run()
    assert not app.exception
    return app


def test_a_restored_cv_needs_no_warning(temp_db, tmp_path):
    """Pipeline marks outdated scores itself; see test_app_pipeline_jobs.py."""
    app = _saved_session(tmp_path, ["Older CV", "Active CV"])
    assert app.session_state["cv_profile"].name == "Active CV"
    assert not app.warning


def test_a_restore_notice_is_shown_once(temp_db, tmp_path):
    storage = LocalStorage(str(tmp_path / "storage"))
    facade.save_workspace(storage, {"cv_id": 999, "page": "pipeline"})
    app = AppTest.from_file(APP, default_timeout=30)
    app.session_state["storage"] = storage
    app.run()
    assert not app.exception
    assert _says(app, "The last active CV is no longer in the database")
    _go(app, "discovery")
    assert not _says(app, "The last active CV is no longer in the database")


# -- Application details ---------------------------------------------------- #


def _details(tmp_path, answers=None):
    profile = CVProfile(name="Synthetic", skills=["Python"])
    cv_id = facade.persist_cv(profile)
    if answers:
        assert facade.save_candidate_profile(cv_id, answers)["ok"]
    return _app(tmp_path, cv_id=cv_id, cv_profile=profile)


def test_a_wrong_notice_period_is_explained_by_its_label(temp_db, tmp_path):
    app = _details(tmp_path)
    _find(app, "text_input", "Notice period in weeks (optional)").set_value("abc")
    _click(app, "Save application details")
    [error] = [item.value for item in app.error if "otice" in item.value]
    assert error.startswith("Notice period in weeks: enter a whole number")
    assert "notice_period_weeks" not in error and "Input should" not in error


@pytest.mark.parametrize(
    ("stored", "shown"), [(130000, "130000"), (42.75, "42.75"), (0, "0")]
)
def test_saved_pay_reads_back_as_typed(temp_db, tmp_path, stored, shown):
    app = _details(tmp_path, {"compensation": {"target": stored}})
    field = _find(app, "text_input", "Expected pay to share on applications (optional)")
    assert field.value == shown


def test_name_and_email_are_not_cut_off_in_tiles(temp_db, tmp_path):
    profile = CVProfile(
        name="Synthetic Candidate With A Long Name",
        email="a.rather.long.address@mail.example.com",
        skills=["Python"],
    )
    app = _app(tmp_path, cv_profile=profile)
    assert not {"Name", "Email"} & {metric.label for metric in app.metric}
    shown = " ".join(item.value for item in app.text)
    assert profile.name in shown and profile.email in shown


# -- Wording ---------------------------------------------------------------- #


@pytest.mark.parametrize("page", ["contacts", "draft"])
def test_ai_notes_name_the_real_control(temp_db, tmp_path, page):
    app = _app(tmp_path, page, cv_profile=CVProfile(name="S"), selected_jobs=[JOB])
    assert not _says(app, "Connect a model in the sidebar")
    assert any("AI settings" in i.value and "Connect AI" in i.value for i in app.info)


def test_pipeline_has_no_developer_pointers(temp_db, tmp_path):
    app = _app(tmp_path, "pipeline")
    assert not _says(app, "README.md")
    assert not _says(app, "sentence-transformers")
    assert not _says(app, "embedder")


def test_board_buttons_say_what_they_do(temp_db, tmp_path):
    job_id = facade.persist_manual_job(JOB)
    app_id = facade.add_to_pipeline(job_id)["application_id"]
    app = _app(tmp_path, "pipeline")
    assert app.button(key=f"adv_{app_id}").label == "Move to Applied"


@pytest.mark.parametrize(
    ("description", "specific"),
    [("Must know Python and SQL.", True), ("A friendly place to work.", False)],
)
def test_interview_prep_says_when_its_questions_are_general(
    temp_db, tmp_path, description, specific
):
    job = JOB.model_copy(update={"description": description})
    app = _app(tmp_path, "draft", cv_profile=CVProfile(name="S"), selected_jobs=[job])
    assert _says(app, "derived from this job description") is specific
    assert _says(app, facade.interview_prep_note(JOB)) is not specific


def test_disabled_primary_buttons_do_not_look_active():
    """The rule must follow the primary ones: equal specificity, last one wins."""
    css = (Path(APP).parent / "assets" / "style.css").read_text(encoding="utf-8")
    disabled = css.index(".stButton > button:disabled")
    assert disabled > css.rindex('.stButton > button[kind="primary"]:hover')
    rule = css[disabled : css.index("}", disabled)]
    assert "background: var(--panel)" in rule and "color: var(--muted)" in rule


# -- Writing without AI ----------------------------------------------------- #


def test_an_email_can_be_written_checked_and_saved_without_ai(temp_db, tmp_path):
    app = _app(tmp_path, "draft", cv_profile=CVProfile(name="S"), selected_jobs=[JOB])
    assert _find(app, "button", "Generate Email").disabled
    _click(app, "Write it myself")
    draft = app.session_state["current_draft"]
    assert (draft.company, draft.job_title, draft.body) == ("Alpha", "Engineer", "")
    headings = {heading.value for heading in app.subheader}
    assert {"Quality Checklist", "Compliance check"} <= headings
    _find(app, "text_area", "Body").set_value("Hello Alpha")
    _click(app, "Save Local")
    storage = app.session_state["storage"]
    [filename] = storage.list_email_drafts()
    assert storage.load_email_draft(filename).body == "Hello Alpha"
    assert not any(b.label == "Write it myself" for b in app.button)
    assert _find(app, "button", "Regenerate").disabled  # nothing to rewrite from


# -- Job boards ------------------------------------------------------------- #


def test_the_default_job_board_needs_no_key_and_has_a_readable_name(temp_db, tmp_path):
    app = _app(tmp_path, "discovery")
    app.radio(key="discovery_mode").set_value("Job boards (API)").run()
    box = _find(app, "selectbox", "Provider")
    assert box.value == "remotive"
    assert box.options[0] == "Remotive"
    assert box.options[-1] == "Adzuna (needs a free API key)"
    assert not _find(app, "text_input", "Keywords (optional)").disabled


def test_job_discovery_speaks_to_job_seekers_not_developers(
    temp_db, tmp_path, monkeypatch
):
    found = {"stored": 2, "errors": [], "method": "jsonld", "ats_type": None}
    monkeypatch.setattr(facade, "discover_from_url", Mock(return_value=found))
    app = _app(tmp_path, "discovery")
    modes = app.radio(key="discovery_mode").options
    shown = [app.radio(key="discovery_mode").help]
    _find(app, "text_input", "Careers page or job board URL").set_value(
        "https://careers.example.com"
    )
    _click(app, "Discover jobs")
    assert _says(app, "2 job")
    for mode in modes:
        app.radio(key="discovery_mode").set_value(mode).run()
        shown += [*_messages(app), *(item.value for item in app.markdown)]
    text = " ".join(item for item in shown if "<style>" not in item)
    for word in ("API-first", "JSON-LD", "aggregator", "deduplicated", "LLM", "ATS"):
        assert word not in text


# -- Typed text and navigation ---------------------------------------------- #


def test_discovery_choices_and_pasted_text_survive_navigation(temp_db, tmp_path):
    app = _app(tmp_path, "discovery")
    app.radio(key="discovery_mode").set_value("Paste Job Description").run()
    _find(app, "text_area", "Paste Job Description").set_value("Half-typed text")
    _find(app, "text_input", "Job Title").set_value("Engineer")
    _find(app, "text_input", "Company Name").set_value("Alpha")
    _go(app, "pipeline")  # the edits and the click arrive together
    _go(app, "export")
    _go(app, "discovery")
    assert app.radio(key="discovery_mode").value == "Paste Job Description"
    assert _find(app, "text_area", "Paste Job Description").value == "Half-typed text"
    assert _find(app, "text_input", "Job Title").value == "Engineer"
    _click(app, "Add Job")
    assert app.session_state["selected_jobs"][0].description == "Half-typed text"
    # Added: the form is ready for the next posting.
    assert _find(app, "text_area", "Paste Job Description").value == ""
    assert _find(app, "text_input", "Job Title").value == ""


def test_incomplete_pasted_job_names_what_is_missing_and_keeps_the_rest(
    temp_db, tmp_path
):
    app = _app(tmp_path, "discovery")
    app.radio(key="discovery_mode").set_value("Paste Job Description").run()
    _find(app, "text_input", "Job Title").set_value("Engineer")
    _find(app, "text_input", "Company Name").set_value("   ")
    _click(app, "Add Job")
    assert app.session_state["selected_jobs"] == []
    [warning] = [item.value for item in app.warning]
    assert "job description" in warning and "company name" in warning
    assert "job title" not in warning
    assert _find(app, "text_input", "Job Title").value == "Engineer"


def test_the_postal_address_does_not_have_to_be_retyped(temp_db, tmp_path):
    app = _app(
        tmp_path,
        "draft",
        cv_profile=CVProfile(name="S"),
        selected_jobs=[JOB],
        current_draft=EmailDraft(subject="s", body="b", company="Alpha"),
    )
    label = "Physical postal address"
    _find(app, "text_input", label).set_value("1 Example Street")
    _go(app, "contacts")
    _go(app, "draft")
    assert _find(app, "text_input", label).value == "1 Example Street"


# -- Feedback that survives the rerun --------------------------------------- #


def test_adding_jobs_confirms_after_the_rerun_and_only_once(temp_db, tmp_path):
    app = _app(tmp_path, "discovery")
    app.radio(key="discovery_mode").set_value("Paste Job Description").run()
    _find(app, "text_area", "Paste Job Description").set_value("Build things")
    _find(app, "text_input", "Job Title").set_value("Engineer")
    _find(app, "text_input", "Company Name").set_value("Alpha")
    _click(app, "Add Job")
    assert any("Added Engineer at Alpha" in item.value for item in app.success)
    app.run()
    assert not any("Added Engineer" in item.value for item in app.success)

    _go(app, "pipeline")
    _click(app, "Add to pipeline")
    assert any("Added to pipeline" in item.value for item in app.success)


def test_a_job_that_was_not_stored_is_not_reported_as_added(
    temp_db, tmp_path, monkeypatch
):
    monkeypatch.setattr(facade, "persist_manual_job", Mock(side_effect=OSError("disk")))
    app = _app(tmp_path, "discovery")
    app.radio(key="discovery_mode").set_value("Paste Job Description").run()
    _find(app, "text_area", "Paste Job Description").set_value("Build things")
    _find(app, "text_input", "Job Title").set_value("Engineer")
    _find(app, "text_input", "Company Name").set_value("Alpha")
    _click(app, "Add Job")
    assert not any("Added" in item.value for item in app.success)
    assert _says(app, "could not be saved or scored")
    assert _find(app, "text_area", "Paste Job Description").value == "Build things"


def test_contact_search_reports_its_result_after_the_rerun(
    temp_db, tmp_path, monkeypatch
):
    from core.llm import LocalLLMClient

    monkeypatch.setattr(
        "core.contact_finder.ContactFinder.find_contacts",
        lambda *_, **__: [ContactCandidate(name="Pat", email="pat@example.test")],
    )
    app = _app(tmp_path, "contacts", llm_client=LocalLLMClient(), selected_jobs=[JOB])
    _click(app, "Search Contacts")
    assert any("Found 1 contact." in item.value for item in app.success)


def _scrolls_to_top(app):
    return any("scrollTo(0, 0)" in item.proto.body for item in app.get("html"))


def test_preparing_without_a_cv_says_why_the_page_changed(temp_db, tmp_path):
    job_id = facade.persist_manual_job(JOB)
    app = _app(tmp_path, "pipeline")
    app.button(key=f"prepare_{job_id}").click().run()
    assert app.session_state["page"] == "onboarding"
    assert any(
        "Engineer at Alpha" in item.value and "CV first" in item.value
        for item in app.info
    )
    # The message is at the top, and the click was low on a long page.
    assert _scrolls_to_top(app)
    app.run()
    assert not _scrolls_to_top(app)
    _go(app, "discovery")
    assert not _says(app, "CV first")


def test_the_cv_saved_message_does_not_outlive_the_save(temp_db, tmp_path):
    """It used to stay over unsaved edits, failed saves and other CVs."""
    app = _app(tmp_path)
    _find(app, "text_input", "Full name").set_value("Synthetic Candidate")
    _find(app, "text_area", "Skills (one per line)").set_value("Python")
    _click(app, "Create CV and check readiness")
    assert any("Your CV is saved" in item.value for item in app.success)
    _find(app, "text_input", "Full name").set_value("Unsaved edit").run()
    assert not any("saved" in item.value for item in app.success)


# -- Exporting -------------------------------------------------------------- #


def _export_downloads(app):
    return [
        element.proto.label
        for element in app.get("download_button")
        if "all data" in element.proto.label
    ]


def test_an_export_says_when_it_was_made(temp_db, tmp_path):
    app = _app(tmp_path, "export")
    _click(app, "Export All Data (ZIP)")
    assert _export_downloads(app)
    _go(app, "pipeline")
    _go(app, "export")
    assert _export_downloads(app)
    today = datetime.now().strftime("%Y-%m-%d")
    assert any(
        f"Created {today}" in item.value and "Later changes are not in it" in item.value
        for item in app.caption
    )


def test_a_failed_export_does_not_offer_the_previous_one(
    temp_db, tmp_path, monkeypatch
):
    app = _app(tmp_path, "export")
    _click(app, "Export All Data (ZIP)")
    monkeypatch.setattr(facade, "export_all_data", Mock(side_effect=OSError(RAW)))
    _click(app, "Export All Data (ZIP)")
    assert any("could not be created" in item.value for item in app.error)
    assert _export_downloads(app) == []


def test_an_incomplete_export_says_so_on_the_page(temp_db, tmp_path):
    storage = LocalStorage(str(tmp_path / "storage"))
    storage.save_email_draft(EmailDraft(subject="s", body="b", company="Alpha"))
    damaged = tmp_path / "storage" / "email_drafts" / "damaged.json"
    damaged.write_text('{"format": "careeragent', encoding="utf-8")
    app = _app(tmp_path, "export")
    _click(app, "Export All Data (ZIP)")
    [warning] = [item.value for item in app.warning]
    assert "1 file could not be read" in warning and "README.txt" in warning
    assert _export_downloads(app)

    damaged.unlink()
    _click(app, "Export All Data (ZIP)")
    assert not app.warning


# -- Raw technical text ----------------------------------------------------- #

RAW = "Synthetic raw detail https://example.test/?app_key=not-a-real-key"


@pytest.mark.parametrize("typed", ["boards.example.com/acme", "ftp://example.com"])
def test_a_link_without_http_is_caught_before_any_request(
    temp_db, tmp_path, monkeypatch, typed
):
    discover = Mock()
    monkeypatch.setattr(facade, "discover_from_url", discover)
    app = _app(tmp_path, "discovery")
    _find(app, "text_input", "Careers page or job board URL").set_value(typed)
    _click(app, "Discover jobs")
    discover.assert_not_called()
    assert _says(app, "starting with https://")


@pytest.mark.parametrize("raised", [True, False])
def test_discovery_failures_give_a_next_step_not_the_exception(
    temp_db, tmp_path, monkeypatch, raised
):
    result = {"stored": 0, "method": "jsonld", "errors": [RAW]}
    monkeypatch.setattr(
        facade,
        "discover_from_url",
        Mock(side_effect=OSError(RAW)) if raised else Mock(return_value=result),
    )
    app = _app(tmp_path, "discovery")
    _find(app, "text_input", "Careers page or job board URL").set_value(
        "https://jobs.example.test"
    )
    _click(app, "Discover jobs")
    assert not _says(app, "Synthetic raw") and not _says(app, "app_key")
    assert _says(app, "Paste Job Description")


@pytest.mark.parametrize("raised", [True, False])
def test_job_board_failures_never_show_the_request(
    temp_db, tmp_path, monkeypatch, raised
):
    result = SimpleNamespace(errors=[RAW], upserted=0, warnings=[])
    monkeypatch.setattr(
        facade,
        "ingest_aggregator",
        Mock(side_effect=OSError(RAW)) if raised else Mock(return_value=result),
    )
    app = _app(tmp_path, "discovery")
    app.radio(key="discovery_mode").set_value("Job boards (API)").run()
    _click(app, "Search job boards")
    assert app.error
    assert not _says(app, "Synthetic raw") and not _says(app, "app_key")


@pytest.mark.parametrize(
    ("page", "function"),
    [
        ("pipeline", "due_followups"),
        ("pipeline", "search_jobs"),
        ("pipeline", "pipeline_board"),
        ("export", "digest_markdown"),
    ],
)
def test_unreadable_data_is_explained_without_the_exception(
    temp_db, tmp_path, monkeypatch, page, function
):
    monkeypatch.setattr(facade, function, Mock(side_effect=OSError(RAW)))
    app = _app(tmp_path, page)
    assert any("database" in item.value for item in app.error)
    assert not _says(app, "Synthetic raw")


def test_failed_generation_keeps_the_draft_and_hides_model_output(
    temp_db, tmp_path, monkeypatch
):
    from core.llm import LocalLLMClient

    for name in ("generate_email", "regenerate_email_with_angle"):
        monkeypatch.setattr(
            f"core.personalization.PersonalizationEngine.{name}",
            Mock(side_effect=Exception(RAW)),
        )
    monkeypatch.setattr(facade, "cover_letter_for_job", Mock(side_effect=OSError(RAW)))
    app = _app(
        tmp_path,
        "draft",
        llm_client=LocalLLMClient(),
        cv_profile=CVProfile(name="S"),
        selected_jobs=[JOB],
        current_draft=EmailDraft(
            subject="s",
            body="My own words",
            company="Alpha",
            personalization_plan=PersonalizationPlan(),
        ),
    )
    for label in ("Generate Email", "Regenerate", "Draft cover letter"):
        _click(app, label)
        assert app.error, label
        assert not _says(app, "Synthetic raw"), label
        assert _find(app, "text_area", "Body").value == "My own words"


def test_missing_sender_details_are_listed_by_label(temp_db, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "core.outreach.verification._default_resolver", lambda _: ["mx.example.test"]
    )
    app = _app(
        tmp_path,
        "draft",
        cv_profile=CVProfile(name="S", email="s@example.test"),
        selected_jobs=[JOB],
        current_draft=EmailDraft(subject="s", body="b", company="Alpha"),
    )
    _find(app, "text_input", "Recipient Email").set_value("hm@example.test")
    _click(app, "Run compliance check")
    [error] = [item.value for item in app.error]
    assert "Physical postal address" in error
    assert "ComplianceConfig" not in error and "postal_address" not in error


def test_a_failed_model_names_the_models_to_choose_from(temp_db, tmp_path):
    """The page was read; only the model failed, and it says what to do."""
    from core.llm import CloudLLMClient

    client = CloudLLMClient(api_key="synthetic-key")
    page = Mock(text="<p>Engineer at Example</p>")
    models = Mock(
        status_code=200, json=Mock(return_value={"data": [{"id": "model-now"}]})
    )
    app = _app(
        tmp_path,
        "discovery",
        llm_client=client,
        llm_provider="Groq (cloud, free tier)",
    )
    app.radio(key="discovery_mode").set_value("Paste Job URL").run()
    _find(app, "text_input", "Job Post URL").set_value("https://jobs.example.test/1")
    with (
        patch("core.job_finder.PoliteFetcher.get", return_value=page),
        patch("core.llm.requests.get", return_value=models),
        patch("core.llm.requests.post", return_value=Mock(status_code=404)),
    ):
        _click(app, "Fetch Job Details")
    [error] = [item.value for item in app.error]
    assert "Currently available: model-now." in error
    assert "site could not be read" not in error and "failed:" not in error


def test_a_page_closed_to_automated_tools_points_to_pasting(temp_db, tmp_path):
    from core.fetching import RobotsDisallowed
    from core.llm import CloudLLMClient

    app = _app(
        tmp_path,
        "discovery",
        llm_client=CloudLLMClient(api_key="synthetic-key"),
        llm_provider="Groq (cloud, free tier)",
    )
    app.radio(key="discovery_mode").set_value("Paste Job URL").run()
    _find(app, "text_input", "Job Post URL").set_value("https://jobs.example.test/1")
    with patch("core.job_finder.PoliteFetcher.get", side_effect=RobotsDisallowed("x")):
        _click(app, "Fetch Job Details")
    [error] = [item.value for item in app.error]
    assert "asks automated tools not to read this page" in error
    assert "Paste Job Description" in error


def test_an_unanswered_contact_search_is_explained(temp_db, tmp_path):
    from core.llm import LocalLLMClient

    refused = OSError("https://search.example.test/?q=private")
    app = _app(tmp_path, "contacts", llm_client=LocalLLMClient(), selected_jobs=[JOB])
    with (
        patch("core.llm.requests.post", side_effect=OSError("no model")),
        patch("core.contact_finder.DDGS") as search,
        patch("core.contact_finder.time.sleep"),
    ):
        search.return_value.text.side_effect = refused
        _click(app, "Search Contacts")
    [error] = [item.value for item in app.error]
    assert "The web search did not answer" in error and "manually" in error
    assert "example.test" not in error and "OSError" not in error


def test_a_rate_limited_model_says_so_and_keeps_the_draft(temp_db, tmp_path):
    """The engine used to hide this behind a basic plan; now it is reported."""
    from core.llm import CloudLLMClient

    app = _app(
        tmp_path,
        "draft",
        llm_client=CloudLLMClient(api_key="synthetic-key"),
        llm_provider="Groq (cloud, free tier)",
        cv_profile=CVProfile(name="S"),
        selected_jobs=[JOB],
        current_draft=EmailDraft(subject="s", body="My own words", company="Alpha"),
    )
    limited = Mock(status_code=429, text="raw provider text", headers={})
    with patch("core.llm.requests.post", return_value=limited):
        _click(app, "Generate Email")
    [error] = [item.value for item in app.error]
    assert "rate limit hit. Wait for the quota window" in error
    assert "raw provider text" not in error and "failed:" not in error
    assert _find(app, "text_area", "Body").value == "My own words"


# -- Importing a long CV ---------------------------------------------------- #


@pytest.mark.parametrize("extra", [0, 1500])
def test_a_partly_read_cv_says_how_much_is_missing(
    temp_db, tmp_path, monkeypatch, extra
):
    from core.cv_parser import MAX_CV_CHARS
    from core.llm import LocalLLMClient

    monkeypatch.setattr(
        LocalLLMClient,
        "generate_json",
        lambda *_, **__: {"name": "Synthetic Candidate", "skills": ["Python"]},
    )
    app = _app(tmp_path, llm_client=LocalLLMClient())
    _find(app, "text_area", "Paste CV text").set_value("x" * (MAX_CV_CHARS + extra))
    _click(app, "Parse CV")
    assert any("CV parsed and saved" in item.value for item in app.success)
    missing = [item.value for item in app.warning if "not read" in item.value]
    if not extra:
        assert missing == []
        return
    [notice] = missing
    assert "last 1,500 characters" in notice and "Build or edit a CV" in notice


# -- A database this version cannot use ------------------------------------- #


def test_a_refused_database_upgrade_says_why_and_offers_no_screen(
    temp_db, tmp_path, monkeypatch
):
    """Screens that cannot save must not look as if they could."""
    with get_session() as session:
        session.execute(text("UPDATE alembic_version SET version_num = 'future'"))
    reset_engine()  # as a new start of the app
    app = AppTest.from_file(APP, default_timeout=30)
    app.session_state["storage"] = LocalStorage(str(tmp_path / "storage"))
    app.run()
    assert not app.exception
    [error] = [item.value for item in app.error]
    assert "newer version of CareerAgent" in error and "Nothing was changed" in error
    assert not app.button and not app.text_input
    assert not (tmp_path / "storage" / "workspace.json").exists()


# -- A cloud model that no longer exists (#17) ------------------------------- #


def _connect_to_groq(monkeypatch, status, models):
    response = Mock(status_code=status)
    response.json.return_value = {"data": [{"id": model} for model in models]}
    monkeypatch.setattr("core.llm.requests.get", Mock(return_value=response))
    monkeypatch.setenv("GROQ_API_KEY", "synthetic-key")
    app = AppTest.from_file(APP, default_timeout=30).run()
    app.radio(key="llm_provider").set_value("Groq (cloud, free tier)").run()
    app.text_input(key="selected_cloud_model").set_value("retired-model").run()
    next(b for b in app.button if b.label == "Connect AI").click().run()
    assert not app.exception
    assert app.session_state["llm_client"] is None
    [error] = [item.value for item in app.error]
    return error


def test_a_retired_cloud_model_names_the_ones_to_choose(temp_db, monkeypatch):
    error = _connect_to_groq(monkeypatch, 200, ["chat-b", "chat-a", "whisper-large"])
    assert "retired-model" in error
    assert "chat-a, chat-b" in error and "whisper" not in error
    assert "GROQ_API_KEY" not in error  # the key was accepted


def test_a_refused_cloud_key_is_not_blamed_on_the_model(temp_db, monkeypatch):
    error = _connect_to_groq(monkeypatch, 401, [])
    assert "GROQ_API_KEY" in error and "retired-model" not in error
