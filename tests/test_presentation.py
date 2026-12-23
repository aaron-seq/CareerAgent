"""Pure presentation helpers (ported from the ui-integration-followup branch)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from core.candidate import CandidateProfile
from core.presentation import (
    GHOST_RISK_THRESHOLD,
    ai_problem,
    amount_text,
    application_details_problem,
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
        ("greenhouse: Client error '404 Not Found' for url 'https://x'", "not found"),
        ("Adzuna needs ADZUNA_APP_ID and ADZUNA_APP_KEY in the", "free API key"),
        ("remotive: Server error '503 Service Unavailable' for url", "try again"),
        ("[Errno -2] Name or service not known", "try again"),
        (None, "try again"),
    ],
)
def test_discovery_problem_replaces_technical_text(error, expected):
    problem = discovery_problem(error)
    assert expected in problem
    assert error is None or error not in problem
    assert "http" not in problem.lower()


@pytest.mark.parametrize("url", ["", "  ", "example.com/jobs", "ftp://x", "https://"])
def test_link_problem_asks_for_a_full_link(url):
    assert "https://" in (link_problem(url) or "")


def test_link_problem_accepts_web_links():
    assert link_problem("https://example.com/jobs") is None
    assert link_problem(" HTTP://example.com ") is None


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("Free-tier rate limit hit. Wait", "limit"),
        ("LLM request timed out.", "too long"),
        ("Model 'x' not found. Please run", "not available"),
        ("API key rejected. Check", "GROQ_API_KEY"),
        ("No API key. Set", "GROQ_API_KEY"),
        ("Response validation failed: private CV text", "try again"),
    ],
)
def test_ai_problem_says_what_to_do_next(error, expected):
    problem = ai_problem(Exception(error))
    assert expected in problem and "private" not in problem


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
