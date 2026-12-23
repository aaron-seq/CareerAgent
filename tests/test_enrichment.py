"""Phase 9 -- enrichment, filters, and alerting."""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx
import pytest
import respx
from dateutil import parser as date_parser

from core.alerting import (
    Digest,
    DigestItem,
    DiscordEmitter,
    TelegramEmitter,
    build_digest,
)
from core.db.repository import CompanyRepository, JobRepository
from core.enrichment import (
    CompanyEnricher,
    GhostAnnotator,
    SalaryEnricher,
    VisaSponsorFilter,
    exclude_ghosts,
    filter_by_min_score,
    ghost_score,
    is_internship,
    is_new_grad,
    parse_salary,
)
from core.models import JobPosting

# --------------------------------------------------------------------------- #
# Salary
# --------------------------------------------------------------------------- #


def test_parse_salary_formats():
    assert parse_salary("$180K - $220K") == (180000, 220000, "USD")
    assert parse_salary("£60,000") == (60000, 60000, "GBP")
    assert parse_salary("80k-100k USD") == (80000, 100000, "USD")
    assert parse_salary("") == (None, None, None)


_NOTHING = (None, None, None)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # What the boards send: Ashby summaries, Remotive free text.
        ("$180K – $220K • 0.1% – 0.2% • Offers Equity", (180000, 220000, "USD")),
        ("CA$100K – CA$140K • Offers Bonus", (100000, 140000, "CAD")),
        ("$40,000 - $60,000", (40000, 60000, "USD")),
        ("$80k-100k + equity", (80000, 100000, "USD")),
        ("OTE $120k", (120000, 120000, "USD")),
        ("80000-100000 USD/year", (80000, 100000, "USD")),
        ("Annual salary: $130,000 to $150,000 plus bonus", (130000, 150000, "USD")),
        # A unit written once covers both ends when the order still holds.
        ("$60-80k", (60000, 80000, "USD")),
        ("$60k-80", (60000, 80000, "USD")),
        ("$60 - $80k", (60000, 80000, "USD")),
        ("60-80K EUR", (60000, 80000, "EUR")),
        ("$500 - $2k per week", (500, 2000, "USD")),
        ("$60,000-80k", (60000, 80000, "USD")),
        ("$60.5k to $75.25k", (60500, 75250, "USD")),
        ("between $80,000 and $100,000", (80000, 100000, "USD")),
        # An explicit currency beats the ambiguous dollar sign.
        ("CAD $100,000 - $120,000", (100000, 120000, "CAD")),
        ("AUD $90k-$110k", (90000, 110000, "AUD")),
        ("$100,000 - $120,000 CAD", (100000, 120000, "CAD")),
        ("CAD$100k", (100000, 100000, "CAD")),
        ("C$100k - C$120k", (100000, 120000, "CAD")),
        ("US$100k", (100000, 100000, "USD")),
        ("$90k (SGD) per year", (90000, 90000, "SGD")),
        ("Salary (€): 60,000 - 70,000", (60000, 70000, "EUR")),
        ("R$120.000", (120000, 120000, None)),
        ("£60,000 - $80,000", _NOTHING),
        # Lakh / crore, including Indian digit grouping.
        ("₹12-18 lakhs", (1200000, 1800000, "INR")),
        ("₹8,00,000 - ₹12,00,000", (800000, 1200000, "INR")),
        ("INR 1.5 - 2 crore", (15000000, 20000000, "INR")),
        ("10-15 LPA", (1000000, 1500000, None)),
        ("₹50k - 1 lakh per month", (50000, 100000, "INR")),
        # Amounts are reported as stated: no period is converted.
        ("$50/hour", (50, 50, "USD")),
        ("$45.50/hr - $60/hr", (45.5, 60, "USD")),
        ("€4,000 - €5,000 per month", (4000, 5000, "EUR")),
        ("£65,000 per annum", (65000, 65000, "GBP")),
        # Grouping other than the comma.
        ("60.000 - 80.000 €", (60000, 80000, "EUR")),
        ("€50.000,00", (50000, 50000, "EUR")),
        ("CHF 100'000", (100000, 100000, "CHF")),
        ("60 000 € - 70 000 €", (60000, 70000, "EUR")),
        # The sign after the amount, as in Quebec: "K$" is no currency.
        ("80k$", (80000, 80000, "USD")),
        ("80 K$ - 100 K$ CAD", (80000, 100000, "CAD")),
        # Open-ended offers name one bound only.
        ("up to $120k", (None, 120000, "USD")),
        ("$80k+", (80000, None, "USD")),
        ("from £45,000", (45000, None, "GBP")),
        ("100000 - 120000", (100000, 120000, None)),
        # Nothing is better than a wrong number.
        ("401k", _NOTHING),
        ("401(k) matching", _NOTHING),
        ("$120k - 401k match", _NOTHING),
        ("5+ years", _NOTHING),
        ("3-5 years", _NOTHING),
        ("24/7", _NOTHING),
        ("10-20%", _NOTHING),
        ("$5M funding", _NOTHING),
        ("$5-10M ARR", _NOTHING),
        ("Raised $500k", _NOTHING),
        ("$5,000 signing bonus", _NOTHING),
        ("$100,000 + $20,000 bonus", _NOTHING),
        ("2024-2025", _NOTHING),
        ("01/02/2026", _NOTHING),
        ("Req 123456", _NOTHING),
        ("10,000 - 20,000 employees", _NOTHING),
        ("$100-$20k", _NOTHING),
        ("$100k New York, $140k San Francisco", _NOTHING),
        ("$100k • $140k", _NOTHING),
        ("$" + "9" * 400, _NOTHING),
        (" " * 494 + "$100,000", _NOTHING),
        ("Competitive", _NOTHING),
        ("   ", _NOTHING),
        (None, _NOTHING),
    ],
)
def test_parse_salary_table(text, expected):
    assert parse_salary(text) == expected


def test_salary_enricher_backfills(session):
    JobRepository(session).upsert(
        JobPosting(title="Eng", company="Acme", salary_range="$100k - $120k"),
        "greenhouse",
        "1",
    )
    session.commit()
    updated = SalaryEnricher().enrich(session)
    session.commit()
    assert updated == 1
    row = JobRepository(session).list()[0]
    assert row.salary_min == 100000 and row.salary_max == 120000


def test_salary_enricher_repairs_values_from_an_earlier_parse(session):
    """Text is the source of truth where a posting has it: old misreads heal."""
    jobs = JobRepository(session)
    misread = jobs.upsert(
        JobPosting(title="Eng", company="Acme", salary_range="CAD $60-80k"), "x", "1"
    )
    misread.salary_min, misread.salary_max = 60.0, 80000.0
    misread.salary_currency = "USD"
    not_pay = jobs.upsert(
        JobPosting(title="PM", company="Acme", salary_range="401k"), "x", "2"
    )
    not_pay.salary_min = not_pay.salary_max = 401000.0
    structured = jobs.upsert(JobPosting(title="SRE", company="Acme"), "x", "3")
    structured.salary_min, structured.salary_currency = 90000.0, "GBP"
    capped = jobs.upsert(
        JobPosting(title="QA", company="Acme", salary_range="up to $90k"), "x", "4"
    )
    session.commit()

    assert SalaryEnricher().enrich(session) == 3
    assert (misread.salary_min, misread.salary_max) == (60000, 80000)
    assert misread.salary_currency == "CAD"
    assert not_pay.salary_min is None and not_pay.salary_max is None
    assert (structured.salary_min, structured.salary_currency) == (90000, "GBP")
    assert (capped.salary_min, capped.salary_max) == (None, 90000)
    assert SalaryEnricher().enrich(session) == 0  # stable on the next refresh


# --------------------------------------------------------------------------- #
# Visa
# --------------------------------------------------------------------------- #


def _uk_register(tmp_path):
    """A CSV in the real Home Office register format (header names matter)."""
    path = tmp_path / "visa_sponsors.csv"
    path.write_text(
        "Organisation Name,Town/City,County,Type & Rating,Route\n"
        "Acme Robotics Ltd,London,,Worker (A rating),Skilled Worker\n"
        "Globex Corporation,Manchester,,Worker (A rating),Skilled Worker\n",
        encoding="utf-8",
    )
    return path


def test_visa_filter_reads_official_uk_format(tmp_path):
    vf = VisaSponsorFilter.from_csv(_uk_register(tmp_path))
    assert vf.loaded is True
    assert len(vf) == 2
    assert vf.is_sponsor("Acme Robotics") is True  # suffix normalized away
    assert vf.is_sponsor("Globex Corporation") is True
    assert vf.is_sponsor("Not On The Register Ltd") is False


def test_visa_filter_uscis_column_name(tmp_path):
    path = tmp_path / "h1b.csv"
    path.write_text(
        "Fiscal Year,Employer (Petitioner) Name,State\n2025,Initech,CA\n",
        encoding="utf-8",
    )
    assert VisaSponsorFilter.from_csv(path).is_sponsor("Initech") is True


def test_visa_filter_without_dataset_is_unknown_never_false(tmp_path):
    """The critical invariant: absence of data must not assert 'not a sponsor'."""
    vf = VisaSponsorFilter.from_csv(tmp_path / "does_not_exist.csv")
    assert vf.loaded is False
    assert vf.is_sponsor("Any Company") is None  # unknown, NOT False


def test_visa_filter_rejects_unrecognized_columns(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("foo,bar\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="employer-name column"):
        VisaSponsorFilter.from_csv(path)


def test_visa_annotate_companies(session, tmp_path):
    CompanyRepository(session).get_or_create("Acme Robotics")
    CompanyRepository(session).get_or_create("Nobody Co")
    session.commit()
    VisaSponsorFilter.from_csv(_uk_register(tmp_path)).annotate(session)
    session.commit()
    from sqlmodel import select

    from core.db.tables import Company

    companies = {c.name: c for c in session.exec(select(Company)).all()}
    assert companies["Acme Robotics"].sponsors_visa is True
    # The UK register is authoritative, so absence here IS a real negative.
    assert companies["Nobody Co"].sponsors_visa is False


def test_visa_annotate_is_noop_without_dataset(session, tmp_path):
    CompanyRepository(session).get_or_create("Acme Robotics")
    session.commit()
    updated = VisaSponsorFilter.from_csv(tmp_path / "missing.csv").annotate(session)
    session.commit()
    assert updated == 0
    from sqlmodel import select

    from core.db.tables import Company

    company = session.exec(select(Company)).first()
    assert company.sponsors_visa is None  # left unknown, not written as False


# --------------------------------------------------------------------------- #
# Company signals
# --------------------------------------------------------------------------- #


def _signals_csv(tmp_path):
    path = tmp_path / "company_signals.csv"
    path.write_text(
        "company_name,glassdoor_rating,had_layoffs\n"
        "Acme Robotics,4.1,true\n"
        "Globex Corporation,,\n",  # present but with no values -> unknown
        encoding="utf-8",
    )
    return path


def test_company_enricher_lookup_and_annotate(session, tmp_path):
    CompanyRepository(session).get_or_create("Acme Robotics")
    session.commit()
    enricher = CompanyEnricher.from_csv(_signals_csv(tmp_path))
    assert enricher.lookup("Acme Robotics").had_layoffs is True
    enricher.annotate(session)
    session.commit()
    from sqlmodel import select

    from core.db.tables import Company

    row = session.exec(select(Company)).first()
    assert row.had_layoffs is True
    assert row.glassdoor_rating == 4.1


def test_company_blank_fields_are_unknown_not_false(tmp_path):
    enricher = CompanyEnricher.from_csv(_signals_csv(tmp_path))
    signal = enricher.lookup("Globex Corporation")
    assert signal is not None
    assert signal.had_layoffs is None  # blank -> unknown, NOT False
    assert signal.glassdoor_rating is None


def test_company_enricher_without_dataset_is_noop(session, tmp_path):
    CompanyRepository(session).get_or_create("Acme Robotics")
    session.commit()
    enricher = CompanyEnricher.from_csv(tmp_path / "missing.csv")
    assert enricher.loaded is False
    assert enricher.lookup("Acme Robotics") is None
    assert enricher.annotate(session) == 0
    session.commit()
    from sqlmodel import select

    from core.db.tables import Company

    row = session.exec(select(Company)).first()
    assert row.had_layoffs is None  # never fabricated as False


# --------------------------------------------------------------------------- #
# Ghost detection
# --------------------------------------------------------------------------- #


def test_ghost_score_old_posting():
    now = datetime(2026, 6, 1)
    old = now - timedelta(days=120)
    assessment = ghost_score(old, now=now, description="x" * 500)
    assert assessment.score >= 0.5
    assert any("days" in r for r in assessment.reasons)


def test_ghost_score_fresh_detailed_posting():
    now = datetime(2026, 6, 1)
    fresh = now - timedelta(days=3)
    assessment = ghost_score(fresh, now=now, description="x" * 500)
    assert assessment.score == 0.0


def test_ghost_score_accepts_dateutil_aware_dates():
    """An offset-carrying board date must agree with its UTC equivalent.

    ``dateutil.parser.parse`` returns an AWARE datetime whenever the source
    string has an offset and a NAIVE one when it doesn't -- both shapes reach
    ``ghost_score`` from the aggregators. The aware one has to be *converted*
    to UTC, not merely stripped of its tzinfo, or the age is wrong by the
    offset. Here 00:00+05:30 is 18:30 UTC the previous day.
    """
    now = datetime(2026, 6, 1)
    aware = date_parser.parse("2026-01-01T00:00:00+05:30")
    assert aware.tzinfo is not None
    equivalent_naive = datetime(2025, 12, 31, 18, 30)

    from_aware = ghost_score(aware, now=now, description="x" * 500)
    from_naive = ghost_score(equivalent_naive, now=now, description="x" * 500)
    assert from_aware.score == from_naive.score
    assert from_aware.reasons == from_naive.reasons


def test_ghost_score_naive_date_against_default_aware_now():
    """The defaulted ``now`` is aware UTC; a naive (UTC) date must not raise."""
    naive = datetime(2020, 1, 1)
    assert ghost_score(naive, description="x" * 500).score >= 0.5


def test_ghost_score_aware_date_against_default_aware_now():
    """The defaulted ``now`` is aware UTC; an aware date must not raise."""
    aware = date_parser.parse("2020-01-01T00:00:00+00:00")
    # No explicit `now` -> exercises the real utc_now() default.
    assessment = ghost_score(aware, description="x" * 500)
    assert assessment.score >= 0.5


def test_ghost_annotator(session):
    now = datetime(2026, 6, 1)
    row = JobRepository(session).upsert(
        JobPosting(title="Eng", company="Acme", description="short"), "greenhouse", "1"
    )
    row.date_posted = now - timedelta(days=100)
    session.add(row)
    session.commit()
    GhostAnnotator().annotate(session, now=now)
    session.commit()
    assert JobRepository(session).list()[0].ghost_score > 0.5


# --------------------------------------------------------------------------- #
# Filters
# --------------------------------------------------------------------------- #


def test_new_grad_and_internship_filters():
    assert is_new_grad("New Grad Software Engineer") is True
    assert is_new_grad("Senior Software Engineer") is False  # senior overrides
    assert is_internship("Summer Engineering Intern") is True
    assert is_internship("Staff Engineer") is False


def test_min_score_and_ghost_filters():
    class Row:
        def __init__(self, score, ghost):
            self.match_score = score
            self.ghost_score = ghost

    rows = [Row(80, 0.1), Row(40, 0.1), Row(90, 0.9)]
    assert len(filter_by_min_score(rows, 60)) == 2
    assert len(exclude_ghosts(rows, max_ghost_score=0.6)) == 2


# --------------------------------------------------------------------------- #
# Alerting
# --------------------------------------------------------------------------- #


def test_build_digest_sorts_by_score_and_skips_duplicates(session):
    repo = JobRepository(session)
    a = repo.upsert(JobPosting(title="A", company="X"), "greenhouse", "1")
    b = repo.upsert(JobPosting(title="B", company="Y"), "greenhouse", "2")
    dup = repo.upsert(JobPosting(title="C", company="Z"), "greenhouse", "3")
    a.match_score, b.match_score, dup.match_score = 50.0, 90.0, 99.0
    dup.is_duplicate = True
    session.add_all([a, b, dup])
    session.commit()

    digest = build_digest(repo.list(include_duplicates=True))
    titles = [i.title for i in digest.items]
    assert titles == ["B", "A"]  # sorted by score, duplicate excluded
    md = digest.to_markdown()
    assert "CareerAgent digest" in md and "90% match" in md
    rss = digest.to_rss()
    assert rss.startswith("<?xml") and "<item>" in rss


@respx.mock
def test_telegram_emitter_sends(session):
    route = respx.post("https://api.telegram.org/bot123:abc/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    repo = JobRepository(session)
    row = repo.upsert(JobPosting(title="A", company="X"), "greenhouse", "1")
    row.match_score = 80.0
    session.add(row)
    session.commit()

    digest = build_digest(repo.list())
    emitter = TelegramEmitter("123:abc", "@me")
    with httpx.Client() as client:
        assert emitter.send(digest, client) is True
    assert route.called


@respx.mock
def test_telegram_emitter_truncates_oversized_digest():
    """Bot API rejects text over 4096 chars; must truncate, not fail outright."""
    route = respx.post("https://api.telegram.org/bot123:abc/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    digest = Digest(
        items=[
            DigestItem(
                title=f"Role {i}" * 20, company=f"Co{i}", url=f"https://x/{i}", score=90
            )
            for i in range(50)
        ]
    )
    assert len(digest.to_markdown()) > 4096  # sanity: the digest is actually oversized

    emitter = TelegramEmitter("123:abc", "@me")
    with httpx.Client() as client:
        assert emitter.send(digest, client) is True
    sent_text = route.calls.last.request.content
    import json as _json

    payload = _json.loads(sent_text)
    assert len(payload["text"]) <= 4096


@respx.mock
def test_telegram_emitter_reports_failure(session):
    respx.post("https://api.telegram.org/bot123:abc/sendMessage").mock(
        return_value=httpx.Response(400, json={"ok": False})
    )
    digest = build_digest([])
    emitter = TelegramEmitter("123:abc", "@me")
    with httpx.Client() as client:
        assert emitter.send(digest, client) is False


@respx.mock
def test_discord_emitter_sends():
    route = respx.post("https://discord.com/api/webhooks/abc/xyz").mock(
        return_value=httpx.Response(204)
    )
    digest = Digest(
        items=[DigestItem(title="A", company="X", url="https://x/1", score=80)]
    )
    emitter = DiscordEmitter("https://discord.com/api/webhooks/abc/xyz")
    with httpx.Client() as client:
        assert emitter.send(digest, client) is True
    assert route.called


@respx.mock
def test_discord_emitter_reports_failure():
    respx.post("https://discord.com/api/webhooks/abc/xyz").mock(
        return_value=httpx.Response(404)
    )
    digest = build_digest([])
    emitter = DiscordEmitter("https://discord.com/api/webhooks/abc/xyz")
    with httpx.Client() as client:
        assert emitter.send(digest, client) is False


def test_rss_channel_has_required_link_element():
    """RSS 2.0 requires <link> on <channel>; falls back to the top item's URL."""
    import xml.etree.ElementTree as ET

    digest = Digest(
        items=[
            DigestItem(
                title="A", company="X", url="https://acme.example/jobs/1", score=90
            )
        ]
    )
    rss = digest.to_rss()
    root = ET.fromstring(rss)
    channel = root.find("channel")
    assert channel.find("link") is not None
    assert channel.find("link").text == "https://acme.example/jobs/1"


def test_rss_channel_link_explicit_override():
    import xml.etree.ElementTree as ET

    digest = Digest(items=[])
    rss = digest.to_rss(feed_link="https://careeragent.local/feed")
    root = ET.fromstring(rss)
    assert root.find("channel/link").text == "https://careeragent.local/feed"


def test_empty_digest_still_valid_rss_and_markdown():
    import xml.etree.ElementTree as ET

    digest = Digest(items=[])
    assert "No new matching jobs" in digest.to_markdown()
    root = ET.fromstring(digest.to_rss())  # must not raise
    assert root.find("channel/link") is not None
