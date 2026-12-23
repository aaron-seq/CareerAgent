"""Tracking writes through real Streamlit reruns: reminders, notes and status."""

from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from streamlit.testing.v1 import AppTest

from core import facade
from core.db import get_session
from core.db.tables import ApplicationRow
from core.models import JobPosting
from core.normalize import utc_now
from core.storage import LocalStorage

APP = str(Path(__file__).resolve().parents[1] / "app.py")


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


def _track(title="Engineer", company="Synthetic", *steps):
    job_id = facade.persist_manual_job(JobPosting(title=title, company=company))
    app_id = facade.add_to_pipeline(job_id)["application_id"]
    for step in steps:
        assert facade.advance_application(app_id, step)["ok"]
    return app_id


def _overdue(app_id, days=10):
    with get_session() as session:
        row = session.get(ApplicationRow, app_id)
        assert row is not None
        row.next_follow_up_at = utc_now() - timedelta(days=days)
        session.add(row)


def _notes(app):
    return next(area for area in app.text_area if area.label == "Notes")


def _stored(app_id):
    with get_session() as session:
        row = session.get(ApplicationRow, app_id)
        assert row is not None
        return row.status.value, row.notes or ""


def test_snoozing_an_overdue_follow_up_clears_it_and_says_when_it_returns(
    temp_db, tmp_path
):
    app_id = _track("Engineer", "Synthetic", "applied")
    _overdue(app_id)
    app = _app(tmp_path)
    assert any("1 follow-up due" in item.value for item in app.warning)
    app.button(key=f"snooze3_{app_id}").click().run()
    assert not app.exception
    assert facade.due_followups() == []
    assert any("Engineer at Synthetic in 3 days" in item.value for item in app.success)
    app.run()
    assert not any("in 3 days" in item.value for item in app.success)


@pytest.mark.parametrize(
    "failure",
    [
        {"return_value": {"ok": False, "error": "Synthetic reason."}},
        {"side_effect": OSError("Synthetic disk path /private")},
    ],
)
def test_failed_snooze_keeps_the_reminder_and_says_so(
    temp_db, tmp_path, monkeypatch, failure
):
    app_id = _track("Engineer", "Synthetic", "applied")
    _overdue(app_id)
    app = _app(tmp_path)
    monkeypatch.setattr(facade, "snooze_followup", Mock(**failure))
    app.button(key=f"snooze7_{app_id}").click().run()
    assert not app.exception
    assert any("reminder was not changed" in item.value for item in app.error)
    assert not any("/private" in item.value for item in app.error)
    assert app.button(key=f"snooze7_{app_id}")


FAILED_WRITES = pytest.mark.parametrize(
    "failure",
    [
        {"return_value": {"ok": False, "error": "Synthetic reason."}},
        {"side_effect": OSError("Synthetic disk path /private")},
    ],
    ids=["reported", "raised"],
)


def _select(app, app_id):
    box = next(box for box in app.selectbox if box.label == "Application")
    box.set_value(app_id).run()
    assert not app.exception


def test_a_note_survives_an_immediate_sidebar_click(temp_db, tmp_path):
    """Issue #68: the blur edit and the navigation click arrive as one rerun."""
    app_id = _track()
    app = _app(tmp_path)
    _notes(app).set_value("Call Sam on Friday")
    app.button(key="nav_export").click().run()
    assert not app.exception
    assert app.session_state["page"] == "export"
    assert _stored(app_id)[1] == "Call Sam on Friday"
    app.button(key="nav_pipeline").click().run()
    assert _notes(app).value == "Call Sam on Friday"
    # A new browser session reads the note back from the database.
    assert _notes(_app(tmp_path)).value == "Call Sam on Friday"


@FAILED_WRITES
def test_failed_note_write_keeps_the_text_and_offers_a_retry(
    temp_db, tmp_path, monkeypatch, failure
):
    app_id = _track()
    assert facade.set_application_notes(app_id, "Original")["ok"]
    app = _app(tmp_path)
    real = facade.set_application_notes
    monkeypatch.setattr(facade, "set_application_notes", Mock(**failure))
    _notes(app).set_value("Corrected").run()
    assert not app.exception
    assert not any("Notes saved" in item.value for item in app.caption)
    assert any("notes are not saved" in item.value for item in app.error)
    assert not any("/private" in item.value for item in app.error)

    # Leaving the page neither loses the text nor hides that it is unsaved.
    app.button(key="nav_export").click().run()
    assert any("notes are not saved" in item.value for item in app.warning)
    app.button(key="nav_pipeline").click().run()
    assert _notes(app).value == "Corrected"
    assert _stored(app_id)[1] == "Original"

    monkeypatch.setattr(facade, "set_application_notes", real)
    app.button(key=f"retry_notes_{app_id}").click().run()
    assert not app.exception
    assert not app.error
    assert any(item.value == "Notes saved." for item in app.caption)
    assert _stored(app_id)[1] == "Corrected"
    app.run()
    assert not any(item.value == "Notes saved." for item in app.caption)


def test_unsaved_notes_stay_with_their_own_application(temp_db, tmp_path, monkeypatch):
    first = _track("First role", "Alpha")
    second = _track("Second role", "Beta")
    assert facade.set_application_notes(second, "Beta note")["ok"]
    app = _app(tmp_path)
    monkeypatch.setattr(
        facade, "set_application_notes", Mock(return_value={"ok": False, "error": "x"})
    )
    _select(app, first)
    _notes(app).set_value("Alpha draft").run()
    _select(app, second)
    assert _notes(app).value == "Beta note"
    assert any("First role" in item.value for item in app.warning)
    _select(app, first)
    assert _notes(app).value == "Alpha draft"


@FAILED_WRITES
@pytest.mark.parametrize("control", ["adv", "detail_adv", "detail_rej", "detail_wd"])
def test_failed_status_change_is_reported_and_keeps_the_status(
    temp_db, tmp_path, monkeypatch, failure, control
):
    app_id = _track("Engineer", "Synthetic", "applied")
    app = _app(tmp_path)
    monkeypatch.setattr(facade, "advance_application", Mock(**failure))
    app.button(key=f"{control}_{app_id}").click().run()
    assert not app.exception
    assert any("status was not changed" in item.value for item in app.error)
    assert not any("/private" in item.value for item in app.error)
    assert not app.session_state["flash"]
    assert _stored(app_id)[0] == "applied"
    assert any("**Applied** (1)" in item.value for item in app.markdown)


@FAILED_WRITES
def test_failed_rejection_from_the_reminder_panel_is_reported(
    temp_db, tmp_path, monkeypatch, failure
):
    app_id = _track("Engineer", "Synthetic", "applied")
    _overdue(app_id)
    app = _app(tmp_path)
    monkeypatch.setattr(facade, "advance_application", Mock(**failure))
    app.button(key=f"rej_{app_id}").click().run()
    assert not app.exception
    assert any("status was not changed" in item.value for item in app.error)
    assert _stored(app_id)[0] == "applied"


def test_a_job_not_applied_for_yet_offers_withdraw_but_not_reject(temp_db, tmp_path):
    """An employer cannot reject what was never sent, so that button always failed."""
    app_id = _track()
    app = _app(tmp_path)
    assert f"detail_rej_{app_id}" not in {button.key for button in app.button}
    app.button(key=f"detail_wd_{app_id}").click().run()
    assert not app.exception and not app.error
    assert _stored(app_id)[0] == "withdrawn"


def test_a_stale_board_explains_the_real_stage_instead_of_moving(temp_db, tmp_path):
    """Another tab closed the application after this board was drawn."""
    app_id = _track()
    app = _app(tmp_path)
    assert facade.advance_application(app_id, "withdrawn")["ok"]
    app.button(key=f"adv_{app_id}").click().run()
    assert not app.exception
    [error] = [item.value for item in app.error]
    assert "Withdrawn" in error and "Applied" in error and "->" not in error
    assert _stored(app_id)[0] == "withdrawn"


def test_a_stale_click_never_skips_a_stage(temp_db, tmp_path):
    """The redrawn board reuses the button for the next stage; it must not fire."""
    app_id = _track()
    app = _app(tmp_path)
    assert facade.advance_application(app_id, "applied")["ok"]
    app.button(key=f"adv_{app_id}").click().run()
    assert not app.exception
    assert _stored(app_id)[0] == "applied"


def test_moving_an_application_confirms_and_keeps_it_selected(temp_db, tmp_path):
    first = _track("First role", "Alpha")
    second = _track("Second role", "Beta")
    app = _app(tmp_path)
    _select(app, second)
    app.button(key=f"detail_adv_{second}").click().run()
    assert not app.exception
    assert _stored(second)[0] == "applied" and _stored(first)[0] == "saved"
    assert any(
        "Second role at Beta" in item.value and "Applied" in item.value
        for item in app.success
    )
    box = next(box for box in app.selectbox if box.label == "Application")
    assert box.value == second
