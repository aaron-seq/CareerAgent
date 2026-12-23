"""Pure presentation helpers (ported from the ui-integration-followup branch)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import httpx
import pytest
import requests
from pydantic import ValidationError

from core import facade
from core.candidate import CandidateProfile
from core.cv_parser import CVParser
from core.db import get_session
from core.fetching import PoliteFetcher
from core.ingestion import AdzunaSource, GreenhouseSource, IngestionService
from core.llm import CloudLLMClient, LLMError, LocalLLMClient
from core.models import EmailDraft, PersonalizationPlan
from core.personalization import PersonalizationEngine
from core.presentation import (
    GHOST_RISK_THRESHOLD,
    ai_problem,
    amount_text,
    application_details_problem,
    cv_import_problem,
    discovery_problem,
    format_relative_date,
    format_salary,
    job_chips,
    link_problem,
    match_quality,
    outreach_problem,
    risk_notes,
    truncate,
)


@pytest.mark.parametrize(
    "args,expected",
    [
        ((120000, 150000, "USD"), "$120k–150k"),
        ((60000, None, "GBP"), "£60k"),
        ((90000, 90000, "EUR"), "€90k"),
        ((85500, None, "USD"), "$85,500"),
        ((100000, 120000, None), "100k–120k"),
        ((None, None, "USD"), None),
    ],
)
def test_format_salary(args, expected):
    assert format_salary(*args) == expected


def test_format_salary_handles_unknown_currency_code():
    assert format_salary(50000, None, "SEK") == "SEK 50k"


@pytest.mark.parametrize(
    "days,expected",
    [
        (0, "today"),
        (1, "yesterday"),
        (3, "3 days ago"),
        (10, "1 week ago"),
        (20, "2 weeks ago"),
        (45, "1 month ago"),
        (90, "3 months ago"),
    ],
)
def test_format_relative_date(days, expected):
    now = datetime(2026, 6, 1)
    assert format_relative_date(now - timedelta(days=days), now=now) == expected


def test_format_relative_date_handles_none_and_future():
    now = datetime(2026, 6, 1)
    assert format_relative_date(None) is None
    assert format_relative_date(now + timedelta(days=2), now=now) == "just posted"


@pytest.mark.parametrize(
    "score,word,tone",
    [
        (92, "Strong match", "good"),
        (60, "Good match", "good"),
        (40, "Fair match", "warn"),
        (10, "Weak match", "bad"),
        (None, "Unscored", "neutral"),
    ],
)
def test_match_quality_words_the_score(score, word, tone):
    assert match_quality(score) == (word, tone)


def test_truncate_cuts_on_a_word_boundary():
    text = "The quick brown fox jumps over the lazy dog"
    result = truncate(text, limit=20)
    assert result.endswith("…")
    assert len(result) <= 21
    assert not result[:-1].endswith(" ")


def test_truncate_leaves_short_text_alone():
    assert truncate("short", limit=50) == "short"
    assert truncate(None) == ""


# --------------------------------------------------------------------------- #
# Job cards
# --------------------------------------------------------------------------- #


def test_job_chips_prioritise_the_useful_facts():
    now = datetime(2026, 6, 1)
    chips = job_chips(
        {
            "remote": True,
            "location": "London",
            "salary_min": 90000,
            "salary_max": 110000,
            "salary_currency": "GBP",
            "date_posted": now - timedelta(days=2),
            "sponsors_visa": True,
        },
        now=now,
    )
    assert chips[0] == "Remote"
    assert "£90k–110k" in chips
    assert "Posted 2 days ago" in chips
    assert "Visa sponsor" in chips


def test_job_chips_omit_missing_data_rather_than_showing_blanks():
    assert job_chips({}) == []
    chips = job_chips({"location": "Berlin"})
    assert chips == ["Berlin"]


def test_risk_notes_flag_ghost_jobs_and_layoffs():
    notes = risk_notes({"ghost_score": 0.8, "had_layoffs": True})
    assert any("ghost" in n.lower() for n in notes)
    assert any("layoff" in n.lower() for n in notes)


def test_risk_notes_stay_quiet_for_healthy_postings():
    assert risk_notes({"ghost_score": 0.1, "had_layoffs": False}) == []
    # Unknown layoff data must not produce a warning.
    assert risk_notes({"ghost_score": None, "had_layoffs": None}) == []


def test_format_relative_date_accepts_iso_strings_and_aware_datetimes():
    now = datetime(2026, 6, 1, 12)
    assert format_relative_date("2026-05-29T12:00:00", now=now) == "3 days ago"
    aware = datetime(2026, 5, 31, 12, tzinfo=timezone.utc)
    assert format_relative_date(aware, now=now) == "yesterday"
    # Aware "now" against a naive stored value (both conventions coexist).
    aware_now = now.replace(tzinfo=timezone.utc)
    assert format_relative_date(now - timedelta(days=1), now=aware_now) == "yesterday"


def test_format_relative_date_never_guesses_on_garbage():
    assert format_relative_date("last Tuesday") is None
    assert format_relative_date("") is None


def test_job_chips_take_the_facade_card_shape():
    # top_jobs() cards carry date_posted as an ISO string.
    chips = job_chips(
        {"date_posted": "2026-05-25T00:00:00", "sponsors_visa": None},
        now=datetime(2026, 6, 1),
    )
    assert chips == ["Posted 1 week ago"]


def test_ghost_threshold_matches_the_pipeline_filter():
    assert risk_notes({"ghost_score": GHOST_RISK_THRESHOLD}) == []
    assert risk_notes({"ghost_score": GHOST_RISK_THRESHOLD + 0.01})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (130000.0, "130000"),
        (1234567.0, "1234567"),
        (42.75, "42.75"),
        (0.0, "0"),
        (0.1, "0.1"),
        (None, ""),
    ],
)
def test_amount_text_shows_the_number_people_typed(value, expected):
    assert amount_text(value) == expected


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        (
            {"availability": {"notice_period_weeks": "abc"}},
            "Notice period in weeks: enter a whole number, such as 4.",
        ),
        (
            {"availability": {"notice_period_weeks": 105}},
            "Notice period in weeks: enter 104 or less.",
        ),
        (
            {"compensation": {"target": "130,000"}},
            "Expected pay: enter a number without commas or symbols, such as 45000.",
        ),
        (
            {"compensation": {"minimum": -1}},
            "Minimum pay fallback: enter 0 or more.",
        ),
        (
            {"compensation": {"currency": "usd"}},
            "Pay currency: use a three-letter code in capitals, such as USD.",
        ),
        (
            {"compensation": {"minimum": 20, "target": 10}},
            "Pay: Expected pay must be at least the minimum pay.",
        ),
        (
            {"demographics": {"pronouns": "x" * 5001}},
            "Pronouns: use at most 5000 characters.",
        ),
        ({"unheard_of": {"nested": 1}, "location": 5}, "Current city or region: "),
    ],
)
def test_application_details_problems_use_the_form_labels(answers, expected):
    with pytest.raises(ValidationError) as caught:
        CandidateProfile.model_validate(answers)
    problem = application_details_problem(caught.value.errors())
    assert problem.startswith(expected)
    assert "Input should" not in problem and "_" not in problem


def test_application_details_problem_covers_an_unlabelled_field():
    problem = application_details_problem(
        [{"loc": ("new_section", 0, "raw_name"), "type": "brand_new", "msg": "raw"}]
    )
    assert problem == "Application details: check this answer and try again."


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("robots.txt disallows fetching this URL", "asks automated tools"),
        ("no JSON-LD JobPosting found on the page", "No job details"),
        ("workday has no public feed adapter; paste", "cannot be read automatically"),
        ("Adzuna needs ADZUNA_APP_ID and ADZUNA_APP_KEY in the", "free API key"),
        ("[Errno -2] Name or service not known", "try again"),
        (None, "try again"),
    ],
)
def test_discovery_problem_replaces_technical_text(error, expected):
    problem = discovery_problem(error)
    assert expected in problem
    assert error is None or error not in problem
    assert "http" not in problem.lower()


@pytest.mark.parametrize(
    ("source", "status", "expected"),
    [
        (GreenhouseSource("acme", "Acme"), 404, "not found"),
        (GreenhouseSource("acme", "Acme"), 403, "refuses automated"),
        (GreenhouseSource("acme", "Acme"), 429, "Wait a few minutes"),
        (GreenhouseSource("acme", "Acme"), 503, "try again"),
        (AdzunaSource("id", "synthetic-key"), 401, "ADZUNA_APP_KEY"),
        (AdzunaSource("id", "synthetic-key"), 403, "ADZUNA_APP_KEY"),
        (AdzunaSource("id", "synthetic-key"), 429, "Wait a few minutes"),
    ],
)
def test_discovery_problem_reads_the_status_the_feeds_report(
    temp_db, source, status, expected
):
    """The error comes from the real service, so its wording cannot drift away."""
    transport = httpx.MockTransport(lambda _: httpx.Response(status))
    with get_session() as session, httpx.Client(transport=transport) as client:
        [error] = IngestionService(session).ingest(source, client=client).errors
    problem = discovery_problem(error)
    assert expected in problem
    assert "synthetic-key" not in problem and "HTTP" not in problem


@pytest.mark.parametrize(
    ("status", "expected"),
    [(404, "not found"), (403, "refuses automated"), (429, "Wait a few minutes")],
)
def test_discovery_problem_reads_the_status_of_a_careers_page(
    temp_db, status, expected
):
    def answer(request):
        return httpx.Response(404 if request.url.path == "/robots.txt" else status)

    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        fetcher = PoliteFetcher(client=client, sleep=lambda _: None)
        result = facade.discover_from_url(
            "https://careers.example.com/x", fetcher=fetcher
        )
    [error] = result["errors"]
    problem = discovery_problem(error)
    assert expected in problem and "careers.example.com" not in problem


@pytest.mark.parametrize("url", ["", "  ", "example.com/jobs", "ftp://x", "https://"])
def test_link_problem_asks_for_a_full_link(url):
    assert "https://" in (link_problem(url) or "")


def test_link_problem_accepts_web_links():
    assert link_problem("https://example.com/jobs") is None
    assert link_problem(" HTTP://example.com ") is None


def _cloud_failure(status):
    answer = Mock(status_code=status, text="raw provider text", headers={})
    models = Mock(
        status_code=200, json=Mock(return_value={"data": [{"id": "model-now"}]})
    )
    return patch.multiple(
        "core.llm.requests",
        post=Mock(return_value=answer),
        get=Mock(return_value=models),
    )


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "GROQ_API_KEY"),
        (404, "Currently available: model-now."),
        (429, "Wait for the quota window"),
        (500, "Try again."),
    ],
)
def test_ai_problem_keeps_the_facts_core_wrote_and_drops_the_rest(status, expected):
    """Real errors, seen the way callers raise them: bare and wrapped."""
    client = CloudLLMClient(api_key="synthetic-key", model="model-retired")
    draft = EmailDraft(
        subject="s", body="b", personalization_plan=PersonalizationPlan()
    )
    calls = [
        lambda: client.generate_json("prompt"),
        lambda: CVParser(client).parse_text("Synthetic CV text. " * 10),
        lambda: PersonalizationEngine(client).regenerate_email_with_angle(
            draft, "impact"
        ),
    ]
    for call in calls:
        with _cloud_failure(status), pytest.raises(Exception) as caught:
            call()
        problem = ai_problem(caught.value)
        assert expected in problem
        assert "raw provider text" not in problem and "failed:" not in problem


def test_ai_problem_hides_connection_details():
    refused = requests.ConnectionError("HTTPConnectionPool(host='localhost')")
    with patch("core.llm.requests.post", side_effect=refused):
        with pytest.raises(LLMError) as caught:
            LocalLLMClient().generate_json("prompt")
    problem = ai_problem(caught.value)
    assert "HTTPConnectionPool" not in problem and "AI settings" in problem


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ValueError("CV text is too short or empty"), "scanned"),
        (ValueError("Could not extract text from PDF."), "scanned"),
        (ValueError("CV parsing failed. Check the selected model"), "Try again."),
        (OSError("/private/tmp/careeragent-cv-1.pdf"), "Try again."),
    ],
)
def test_cv_import_problem_separates_the_file_from_the_model(error, expected):
    problem = cv_import_problem(error)
    assert expected in problem and "/private" not in problem


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("recipient is on the suppression list", "opted out"),
        ("no recipient email", "Add a recipient email"),
        ("missing or incomplete LIA (GDPR)", "LIA purpose"),
        ("unverifiable email: invalid syntax", "not a valid email address"),
        ("unverifiable email: no MX record for domain", "does not accept mail"),
        ("unverifiable email: MX lookup unavailable; retry", "try again"),
        ("send cap or minimum interval reached for this window", "limit"),
        ("something new", "could not be cleared"),
    ],
)
def test_outreach_problem_explains_each_gate_reason(reason, expected):
    assert expected in outreach_problem(reason)
