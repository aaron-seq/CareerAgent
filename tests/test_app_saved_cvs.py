"""Choosing among many saved CVs through real Streamlit reruns."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from streamlit.testing.v1 import AppTest

from core import facade
from core.models import CVProfile, EmailDraft
from core.storage import LocalStorage

APP = str(Path(__file__).resolve().parents[1] / "app.py")


def _app(tmp_path, **state):
    app = AppTest.from_file(APP, default_timeout=30)
    app.session_state["storage"] = LocalStorage(str(tmp_path / "storage"))
    for key, value in state.items():
        app.session_state[key] = value
    app.run()
    assert not app.exception
    return app


def _picker(app):
    return next(box for box in app.selectbox if box.label == "Saved profile")


def _button(app, label):
    return next(button for button in app.button if button.label == label)


@pytest.fixture
def saved_ids(temp_db):
    return [facade.persist_cv(CVProfile(name=f"CV {i}")) for i in range(25)]


def test_a_cv_older_than_the_newest_20_can_be_restored(saved_ids, tmp_path):
    app = _app(tmp_path)
    assert len(_picker(app).options) == 20
    chosen = saved_ids[-3]
    _picker(app).set_value(chosen).run()
    _button(app, "Show 5 older CVs").click().run()
    assert not app.exception
    assert len(_picker(app).options) == 25
    assert _picker(app).value == chosen
    assert not any("older CV" in button.label for button in app.button)
    _picker(app).set_value(saved_ids[0]).run()
    _button(app, "Use this CV").click().run()
    assert not app.exception
    assert app.session_state["cv_id"] == saved_ids[0]
    assert app.session_state["cv_profile"].name == "CV 0"
    assert facade.saved_cv_count() == 25  # restoring is not a new snapshot


def test_the_active_cv_is_always_listed(saved_ids, tmp_path):
    app = _app(tmp_path, cv_id=saved_ids[0], cv_profile=facade.load_cv(saved_ids[0]))
    options = _picker(app).options
    assert len(options) == 21
    assert [option for option in options if "in use" in option] == ["CV 0 - in use now"]
    _button(app, "Show 5 older CVs").click().run()
    options = _picker(app).options
    assert len(options) == 25
    assert sum("in use" in option for option in options) == 1


def test_failures_keep_the_active_cv_and_its_draft(saved_ids, tmp_path, monkeypatch):
    draft = EmailDraft(subject="Mine", body="Unsaved", company="Example")
    active = facade.load_cv(saved_ids[5])
    app = _app(tmp_path, cv_id=saved_ids[5], cv_profile=active, current_draft=draft)
    monkeypatch.setattr(facade, "load_cv", Mock(return_value=None))
    _picker(app).set_value(saved_ids[-1]).run()
    _button(app, "Use this CV").click().run()
    assert not app.exception
    assert any("profile is unavailable" in item.value for item in app.error)

    monkeypatch.setattr(
        facade, "saved_cv_profiles", Mock(side_effect=OSError("Synthetic failure"))
    )
    app.run()
    assert not app.exception
    assert any("could not be listed" in item.value for item in app.warning)
    assert not any("Synthetic failure" in item.value for item in app.warning)
    assert app.session_state["cv_profile"] == active
    assert app.session_state["current_draft"] == draft


def test_an_empty_list_says_where_saved_cvs_will_appear(temp_db, tmp_path):
    app = _app(tmp_path)
    assert any("No saved CVs yet" in item.value for item in app.caption)
    assert not any(box.label == "Saved profile" for box in app.selectbox)
