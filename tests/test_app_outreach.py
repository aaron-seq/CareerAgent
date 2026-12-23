"""Exercise real Streamlit reruns with fake Gmail and DNS boundaries."""

from pathlib import Path
from unittest.mock import Mock

from streamlit.testing.v1 import AppTest

from core import facade
from core.llm import LocalLLMClient
from core.models import (
    ContactCandidate,
    CVProfile,
    EmailDraft,
    JobPosting,
    WhatsAppDraft,
)
from core.storage import LocalStorage


def _draft_studio(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "core.outreach.verification._default_resolver",
        lambda domain: ["mx.example.test"],
    )
    gmail = Mock()
    gmail.create_draft.return_value = "synthetic-draft-id"
    at = AppTest.from_file(
        str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30
    )
    initial_state = {
        "page": "draft",
        "llm_client": LocalLLMClient(),
        "cv_profile": CVProfile(name="Ada", email="ada@example.test"),
        "selected_jobs": [JobPosting(title="Engineer", company="Example")],
        "found_contacts": {
            "Example": [
                ContactCandidate(name="Hiring Manager", email="hm@example.test")
            ]
        },
        "current_draft": EmailDraft(
            subject="Application",
            body="I would love to discuss Example's role.",
            recipient_email="hm@example.test",
            company="Example",
        ),
        "gmail_client": gmail,
        "storage": LocalStorage(str(tmp_path / "storage")),
    }
    for key, value in initial_state.items():
        at.session_state[key] = value
    at.run()
    assert not at.exception
    next(
        field for field in at.text_input if field.label == "Physical postal address"
    ).set_value("1 Example Street").run()
    return at, gmail


def test_gmail_action_survives_rerun_and_uses_compliant_body(
    temp_db, tmp_path, monkeypatch
):
    at, gmail = _draft_studio(tmp_path, monkeypatch)
    next(
        button for button in at.button if button.label == "Run compliance check"
    ).click().run()
    next(
        button for button in at.button if button.label == "Create Gmail Draft"
    ).click().run()
    assert not at.exception
    gmail.create_draft.assert_called_once()
    kwargs = gmail.create_draft.call_args.kwargs
    assert kwargs["to"] == "hm@example.test"
    assert "1 Example Street" in kwargs["body"]
    assert "To opt out" in kwargs["body"]


def test_opt_out_after_preview_is_rechecked_at_gmail_action(
    temp_db, tmp_path, monkeypatch
):
    at, gmail = _draft_studio(tmp_path, monkeypatch)
    next(
        button for button in at.button if button.label == "Run compliance check"
    ).click().run()
    facade.record_opt_out("hm@example.test")
    next(
        button for button in at.button if button.label == "Create Gmail Draft"
    ).click().run()
    assert not at.exception
    gmail.create_draft.assert_not_called()
    assert any("suppression" in error.value for error in at.error)


def _click(at, label):
    next(button for button in at.button if button.label == label).click().run()
    assert not at.exception


def _opt_out(at, address):
    next(f for f in at.text_input if f.label == "Address that opted out").set_value(
        address
    )
    _click(at, "Record opt-out")


def test_a_recorded_opt_out_blocks_drafts_to_that_person(
    temp_db, tmp_path, monkeypatch
):
    """CLAUDE.md guardrail 5: until now no screen could record one."""
    at, gmail = _draft_studio(tmp_path, monkeypatch)
    _opt_out(at, "  HM@Example.test ")
    [success] = [item.value for item in at.success]
    assert "HM@Example.test" in success and "blocked" in success
    field = next(f for f in at.text_input if f.label == "Address that opted out")
    assert field.value == ""

    for action in ("Run compliance check", "Create Gmail Draft"):
        _click(at, action)
        [error] = [item.value for item in at.error]
        assert "opted out" in error
    gmail.create_draft.assert_not_called()


def test_a_mistyped_opt_out_is_kept_for_correction(temp_db, tmp_path, monkeypatch):
    at, _ = _draft_studio(tmp_path, monkeypatch)
    for address in ("", "hm@example"):
        _opt_out(at, address)
        assert any("valid email address" in item.value for item in at.error)
        assert not at.success
        field = next(f for f in at.text_input if f.label == "Address that opted out")
        assert field.value == address


def test_an_opt_out_that_was_not_stored_is_not_confirmed(
    temp_db, tmp_path, monkeypatch
):
    at, _ = _draft_studio(tmp_path, monkeypatch)
    monkeypatch.setattr(facade, "record_opt_out", Mock(side_effect=OSError("raw")))
    _opt_out(at, "hm@example.test")
    [error] = [item.value for item in at.error]
    assert "not recorded" in error and "raw" not in error
    assert not at.success


def test_a_failed_local_copy_is_not_reported_as_a_gmail_failure(
    temp_db, tmp_path, monkeypatch
):
    """The draft is in Gmail; trying the whole action again would add another."""
    at, gmail = _draft_studio(tmp_path, monkeypatch)
    storage = at.session_state["storage"]
    real = storage.save_email_draft
    monkeypatch.setattr(storage, "save_email_draft", Mock(side_effect=OSError("raw")))
    _click(at, "Create Gmail Draft")
    assert not at.error
    [warning] = [item.value for item in at.warning]
    assert "synthetic-draft-id" in warning and "Save Local" in warning
    assert "raw" not in warning
    assert at.session_state["draft_history"] == []

    monkeypatch.setattr(storage, "save_email_draft", real)
    _click(at, "Save Local")
    assert gmail.create_draft.call_count == 1
    [filename] = storage.list_email_drafts()
    assert storage.load_email_draft(filename).gmail_draft_id == "synthetic-draft-id"
    assert len(at.session_state["draft_history"]) == 1


def test_history_keeps_what_was_saved_not_later_edits(temp_db, tmp_path, monkeypatch):
    at, _ = _draft_studio(tmp_path, monkeypatch)
    _click(at, "Save Local")
    body = next(area for area in at.text_area if area.label == "Body")
    body.set_value("Edited later").run()
    [saved] = at.session_state["draft_history"]
    assert saved.body == "I would love to discuss Example's role."


def test_a_whatsapp_message_is_shown_when_its_copy_cannot_be_saved(
    temp_db, tmp_path, monkeypatch
):
    at, _ = _draft_studio(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "core.personalization.PersonalizationEngine.generate_whatsapp_message",
        lambda *_, **__: WhatsAppDraft(
            message="Hello there", click_to_chat_url="https://wa.me/?text=Hello"
        ),
    )
    monkeypatch.setattr(
        at.session_state["storage"], "save_whatsapp_draft", Mock(side_effect=OSError())
    )
    _click(at, "WhatsApp Link")
    assert not at.error
    assert any("copy could not be saved" in item.value for item in at.warning)
    assert any(item.value == "Hello there" for item in at.code)


def test_initialize_does_not_connect_an_uninstalled_model(temp_db, monkeypatch):
    monkeypatch.setattr("core.llm.LocalLLMClient.check_connection", lambda self: True)
    monkeypatch.setattr(
        "core.llm.LocalLLMClient.check_model_availability", lambda self, model: False
    )
    at = AppTest.from_file(
        str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30
    ).run()
    next(button for button in at.button if button.label == "Connect AI").click().run()
    assert not at.exception
    assert at.session_state["llm_client"] is None
    assert any("model" in error.value.lower() for error in at.error)


def test_switching_provider_disconnects_the_previous_client(temp_db):
    at = AppTest.from_file(
        str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30
    )
    at.session_state["llm_client"] = LocalLLMClient()
    at.run()
    assert at.session_state["llm_client"] is not None
    at.radio(key="llm_provider").set_value("Groq (cloud, free tier)").run()
    assert not at.exception
    assert at.session_state["llm_client"] is None
