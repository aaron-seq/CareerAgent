"""Keyword, location and source filters apply before the result limit (#74)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import facade
from core.db import get_session
from core.db.repository import JobRepository
from core.enrichment.filters import matches_words
from core.models import CVProfile, JobPosting

_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _store(source: str = "remotive", source_id: str = "", **fields) -> None:
    remote = fields.pop("remote", False)
    posted = fields.pop("date_posted", None)
    job = JobPosting(**{"company": "Example", **fields})
    with get_session() as session:
        row = JobRepository(session).upsert(job, source, source_id or job.title)
        row.remote = remote
        row.date_posted = posted
        session.add(row)


@pytest.fixture
def crowded(temp_db):
    """More postings than one page, with the relevant one far down the list."""
    for index in range(40):
        _store(title=f"Office Role {index}", description="Filing.", location="Leeds")
    _store(
        source="arbeitnow",
        title="Pflegefachkraft",
        company="Klinik Beispiel",
        description="Station für Chirurgie",
        location="Zürich, Schweiz",
    )


def _titles(result) -> list[str]:
    return [job["title"] for job in result["jobs"]]


@pytest.mark.parametrize(
    "filters",
    [
        {"query": "pflegefachkraft"},
        {"query": "CHIRURGIE klinik"},  # any order, across title/company/text
        {"query": "für"},
        {"location": "zurich"},
        {"location": "ZÜRICH, schweiz"},
        {"source": "arbeitnow"},
        {"query": "station", "location": "schweiz", "source": "arbeitnow"},
    ],
)
def test_filters_reach_jobs_beyond_the_page_limit(crowded, filters):
    assert "Pflegefachkraft" not in _titles(facade.search_jobs(limit=25))
    result = facade.search_jobs(limit=25, **filters)
    assert _titles(result) == ["Pflegefachkraft"]
    assert result["total"] == 1
    assert result["available"] == 41


def test_counts_describe_the_whole_result_not_the_page(crowded):
    everything = facade.search_jobs(limit=25)
    assert len(everything["jobs"]) == 25
    assert everything["total"] == everything["available"] == 41
    filtered = facade.search_jobs(limit=25, query="office")
    assert len(filtered["jobs"]) == 25
    assert (filtered["total"], filtered["available"]) == (40, 41)


def test_every_word_must_match(crowded):
    result = facade.search_jobs(query="office surgeon")
    assert result["jobs"] == []
    assert (result["total"], result["available"]) == (0, 41)


def test_blank_filters_and_an_empty_database_are_not_errors(temp_db):
    empty = facade.search_jobs(query="python", location="Paris", source="lever")
    assert empty == {
        "jobs": [],
        "total": 0,
        "available": 0,
        "stale_scores": 0,
        "sources": [],
    }
    _store(title="Engineer")
    assert facade.search_jobs(query="  ", location="", source="")["total"] == 1


def test_sources_list_ignores_filters_and_cards_keep_attribution(crowded):
    result = facade.search_jobs(source="remotive", query="office role 7")
    assert result["sources"] == ["arbeitnow", "remotive"]
    card = result["jobs"][0]
    assert card["source"] == "remotive"
    assert card["attribution"] == facade.attribution_notice("remotive")
    assert card["attribution"]


def test_remote_jobs_answer_a_remote_location_search(temp_db):
    _store(title="Flagged", location="Anywhere", remote=True)
    _store(title="No location", remote=False)
    _store(title="On site", location="Berlin")
    assert _titles(facade.search_jobs(location="Remote")) == ["Flagged"]


def test_unscored_jobs_browse_newest_first_with_stable_ties(temp_db):
    _store(title="Undated A")
    _store(title="Old", date_posted=_NOW - timedelta(days=30))
    _store(title="New", date_posted=_NOW)
    _store(title="Undated B")
    expected = ["New", "Old", "Undated A", "Undated B"]
    assert _titles(facade.search_jobs()) == expected
    assert _titles(facade.search_jobs(limit=3)) == expected[:3]


def test_text_filters_do_not_change_scores_or_explanations(temp_db):
    cv = CVProfile(skills=["Python"])
    _store(title="Engineer", description="Python services", tech_stack=["Python"])
    facade.refresh_matches(cv)
    plain = facade.search_jobs(cv=cv)["jobs"][0]
    searched = facade.search_jobs(cv=cv, query="services")["jobs"][0]
    assert searched == plain
    assert "services" not in searched["matched"] + searched["missing"]


def test_stale_scores_are_counted_even_when_a_minimum_hides_them(temp_db):
    _store(title="Engineer", description="Python", tech_stack=["Python"])
    facade.refresh_matches(CVProfile(skills=["Python"]))
    other = CVProfile(skills=["Rust"])
    result = facade.search_jobs(cv=other, min_score=10)
    assert (result["total"], result["stale_scores"]) == (0, 1)
    assert facade.search_jobs(cv=other, query="absent")["stale_scores"] == 0


def test_blacklisted_employers_stay_out_of_results_and_counts(temp_db):
    _store(title="Hidden", company="Blocked Ltd", source="lever")
    _store(title="Shown")
    facade.blacklist_company("Blocked")
    result = facade.search_jobs()
    assert _titles(result) == ["Shown"]
    assert (result["available"], result["sources"]) == (1, ["remotive"])


@pytest.mark.parametrize(
    "query,text,expected",
    [
        ("", "anything", True),
        ("c++", "C++ developer", True),
        ("C#, .NET", "Senior .net and c# engineer", True),
        ("strasse", "Hauptstraße 1", True),
        ("Malmo", "Malmo\u0308", True),  # decomposed accent
        ("инженер", "Старший ИНЖЕНЕР", True),
        ("データ", "データサイエンティスト", True),
        ("nurse", None, False),
        ("50%", "500 people", False),  # no wildcard meaning
    ],
)
def test_matches_words(query, text, expected):
    assert matches_words(query, text) is expected
