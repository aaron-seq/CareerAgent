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
