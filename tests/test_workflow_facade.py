"""Persistence-to-workflow boundaries used by the guided application UI."""

from datetime import datetime

import pytest

from core import facade
from core.db import get_session
from core.db.repository import JobRepository
from core.db.tables import CVProfileRow
from core.models import CVProfile, JobPosting
from core.storage import LocalStorage


def test_saved_profiles_are_recent_metadata_and_explicitly_loadable(temp_db):
    first = facade.persist_cv(CVProfile(name="First", raw_text="Private older CV"))
    second = facade.persist_cv(CVProfile(name="Second", raw_text="Private newer CV"))
    with get_session() as session:
        for cv_id in (first, second):
            session.get(CVProfileRow, cv_id).created_at = datetime(2026, 10, 16)
    summaries = facade.saved_cv_profiles(limit=1)
    assert summaries == [
        {
            "id": second,
            "name": "Second",
            "created_at": "2026-10-16T00:00:00+00:00",
            "saved_label": "16 Oct 2026, 00:00 UTC",
        }
    ]
    assert facade.load_cv(summaries[0]["id"]).raw_text == "Private newer CV"
    assert facade.load_cv(9999) is None


@pytest.mark.parametrize("limit", [0, -1, 101])
def test_saved_profile_list_is_bounded(temp_db, limit):
    with pytest.raises(ValueError, match="limit"):
        facade.saved_cv_profiles(limit)


def test_api_job_keeps_source_and_can_enter_draft_workflow(temp_db):
    job = JobPosting(
        title="Engineer",
        company="Example",
        url="https://remoteok.com/remote-jobs/123",
        description="Build Python services.",
        tech_stack=["Python"],
        requirements=["API experience"],
    )
    with get_session() as session:
        job_id = JobRepository(session).upsert(job, "remoteok", "123").id
    card = facade.top_jobs()[0]
    assert card["source"] == "remoteok"
    assert card["source_id"] == "123"
    assert card["attribution"] == facade.attribution_notice("remoteok")
    assert facade.job_for_drafting(job_id) == job
    assert facade.job_for_drafting(9999) is None
    assert facade.add_to_pipeline(job_id)["ok"]
    assert facade.pipeline_board()["saved"][0]["job_id"] == job_id


@pytest.mark.parametrize("url", [None, "https://example.test/jobs/123"])
def test_manual_job_save_updates_existing_posting_and_bridges_pipeline(temp_db, url):
    job = JobPosting(title="Engineer", company="Example", url=url, description="Old")
    job_id = facade.persist_manual_job(job)
    updated = job.model_copy(update={"description": "Updated posting"})
    assert facade.persist_manual_job(updated) == job_id
    assert facade.job_for_drafting(job_id).description == "Updated posting"
    cards = facade.top_jobs()
    assert len(cards) == 1
    assert cards[0]["source"] == "manual"
    assert facade.add_to_pipeline(job_id)["ok"]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("San Jose, CA", "San Jose, Costa Rica"),
        ("US, CA, Santa Clara", "US, CA, San Francisco"),
        ("東京", "大阪"),
    ],
)
def test_one_title_in_two_places_is_two_jobs_everywhere(
    temp_db, tmp_path, first, second
):
    storage = LocalStorage(str(tmp_path / "data"))
    ids, files = [], set()
    for place in (first, second):
        job = JobPosting(
            title="Engineer", company="Acme", location=place, description=place
        )
        ids.append(facade.persist_manual_job(job))
        files.add(storage.save_job_posting(job))
    assert ids[0] != ids[1]
    assert [facade.job_for_drafting(i).description for i in ids] == [first, second]
    assert len(files) == 2
    cv_id = facade.persist_cv(CVProfile(name="Synthetic", raw_text="CV"))
    assert [facade.add_to_pipeline(i, cv_id)["ok"] for i in ids] == [True, True]
    assert [facade.add_to_pipeline(i, cv_id)["ok"] for i in ids] == [False, False]


def test_older_saved_profiles_are_reachable_in_a_stable_order(temp_db, monkeypatch):
    """Issue #72: everything past the newest 20 was unreachable."""
    ids = [facade.persist_cv(CVProfile(name=f"CV {i}")) for i in range(45)]
    with get_session() as session:
        for cv_id in ids:  # one shared timestamp leaves the id as the tie-break
            session.get(CVProfileRow, cv_id).created_at = datetime(2026, 10, 16)
        session.add(CVProfileRow(name="Row without a CV"))
    # Listing names must not open anyone's CV.
    monkeypatch.setattr(
        "core.db.crypto.decrypt",
        lambda _: pytest.fail("Listing decrypted a candidate payload"),
    )
    pages = [facade.saved_cv_profiles(offset=offset) for offset in (0, 20, 40, 60)]
    assert [len(page) for page in pages] == [20, 20, 5, 0]
    assert [item["id"] for page in pages for item in page] == ids[::-1]
    assert facade.saved_cv_count() == 45
    with pytest.raises(ValueError, match="offset"):
        facade.saved_cv_profiles(offset=-1)
    with pytest.raises(pytest.fail.Exception, match="decrypted"):
        facade.load_cv(ids[0])  # the guard above does see a real decryption
