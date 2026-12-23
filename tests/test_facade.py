"""Tests for the UI facade (the boundary app.py calls into)."""

from __future__ import annotations

import httpx
import pytest
import respx

from core import facade
from core.db.repository import CompanyRepository, JobRepository
from core.db.tables import Company
from core.models import CVProfile, EmailDraft, Experience, JobPosting
from core.outreach import ComplianceConfig, LIARecord


def _cv() -> CVProfile:
    return CVProfile(
        name="Ada Lovelace",
        email="ada@example.com",
        skills=["Python", "PyTorch"],
        experiences=[
            Experience(
                title="ML Eng",
                company="AI Co",
                duration="3y",
                technologies=["Python", "PyTorch"],
            )
        ],
    )


def test_persist_and_load_cv(temp_db):
    cv_id = facade.persist_cv(_cv())
    loaded = facade.load_cv(cv_id)
    assert loaded is not None and loaded.name == "Ada Lovelace"


@respx.mock
def test_ingest_score_and_top_jobs(temp_db):
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "Machine Learning Engineer",
                        "location": {"name": "Remote"},
                        "absolute_url": "u1",
                        "content": "Python and PyTorch.",
                    },
                    {
                        "id": 2,
                        "title": "Accountant",
                        "location": {"name": "NYC"},
                        "absolute_url": "u2",
                        "content": "Tax filings.",
                    },
                ]
            },
        )
    )
    with httpx.Client() as client:
        result = facade.ingest_ats("greenhouse", "stripe", "Stripe", client=client)
    assert result.upserted == 2

    facade.refresh_matches(_cv())
    jobs = facade.top_jobs(cv=_cv())
    assert jobs[0]["title"] == "Machine Learning Engineer"  # best match first
    assert jobs[0]["score"] >= jobs[-1]["score"]
    assert "python" in jobs[0]["matched"]


@respx.mock
def test_pipeline_flow(temp_db):
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "ML Engineer",
                        "location": {"name": "Remote"},
                        "absolute_url": "u1",
                        "content": "ML",
                    }
                ]
            },
        )
    )
    with httpx.Client() as client:
        facade.ingest_ats("greenhouse", "stripe", "Stripe", client=client)
    job = facade.top_jobs()[0]

    added = facade.add_to_pipeline(job["id"])
    assert added["ok"] is True
    app_id = added["application_id"]

    # Duplicate is prevented.
    assert facade.add_to_pipeline(job["id"])["ok"] is False

    # Advance and see it move on the board.
    assert facade.advance_application(app_id, "applied")["ok"] is True
    board = facade.pipeline_board()
    assert len(board["applied"]) == 1
    assert facade.funnel()["reached"]["applied"] == 1


def test_advance_illegal_transition_returns_error(temp_db):
    # No such application.
    assert facade.advance_application(999, "applied")["ok"] is False
    job_id = facade.persist_manual_job(JobPosting(title="Engineer", company="Acme"))
    app_id = facade.add_to_pipeline(job_id)["application_id"]
    assert facade.advance_application(app_id, "applied")["ok"]
    # Errors reach the screen as they are, so they name stages, not enum text.
    illegal = facade.advance_application(app_id, "offer")
    assert illegal["ok"] is False
    assert illegal["error"] == "It is at Applied, which cannot move to Offer."
    unknown = facade.advance_application(app_id, "ghosted")
    assert unknown == {"ok": False, "error": "Choose one of the listed stages."}


def test_compliance_gate_and_opt_out(temp_db):
    config = ComplianceConfig(
        sender_name="Ada",
        sender_email="ada@example.com",
        postal_address="1 Analytical Way",
        unsubscribe="mailto:ada@example.com",
    )
    lia = LIARecord(campaign="c", purpose="p", necessity="n", balancing="b")
    draft = EmailDraft(
        subject="Hi", body="Hello", recipient_email="hm@corp.com", company="Corp"
    )
    decision = facade.compliance_gate(draft, config, lia, resolver=lambda d: ["mx"])
    assert decision.allowed is True

    facade.record_opt_out("hm@corp.com")
    blocked = facade.compliance_gate(draft, config, lia, resolver=lambda d: ["mx"])
    assert blocked.allowed is False


def test_unsupported_ats_raises(temp_db):
    with pytest.raises(ValueError):
        facade.ingest_ats("workday", "acme")


def test_outreach_quota_survives_service_recreation(temp_db):
    from core.db import get_session
    from core.db.repository import DraftRepository

    config = ComplianceConfig(
        "Ada", "ada@example.test", "1 Example Street", "mailto:ada@example.test"
    )
    lia = LIARecord(campaign="c", purpose="p", necessity="n", balancing="b")
    draft = EmailDraft(subject="Hi", body="Hello", recipient_email="hm@example.test")
    with get_session() as session:
        for index in range(25):
            DraftRepository(session).save(
                draft.model_copy(update={"gmail_draft_id": f"saved-{index}"})
            )
    decision = facade.compliance_gate(draft, config, lia, resolver=lambda _: ["mx"])
    assert not decision.allowed
    assert "cap" in decision.reason


def test_concurrent_gmail_creations_share_the_same_quota(temp_db):
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import Mock

    config = ComplianceConfig(
        "Ada", "ada@example.test", "1 Example Street", "mailto:ada@example.test"
    )
    lia = LIARecord(campaign="c", purpose="p", necessity="n", balancing="b")
    draft = EmailDraft(subject="Hi", body="Hello", recipient_email="hm@example.test")
    gmail = Mock()
    gmail.create_draft.return_value = "synthetic-id"

    def create():
        try:
            facade.create_gmail_draft(
                draft, config, lia, gmail, resolver=lambda _: ["mx"]
            )
            return True
        except ValueError as error:
            assert "cap" in str(error) or "interval" in str(error)
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: create(), range(2)))
    assert results.count(True) == 1
    gmail.create_draft.assert_called_once()


# --------------------------------------------------------------------------- #
# Aggregator ingestion
# --------------------------------------------------------------------------- #


@respx.mock
def test_ingest_aggregator_remotive(temp_db):
    respx.get(url__regex=r"https://remotive\.com/api/remote-jobs.*").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 7,
                        "title": "Remote Python Dev",
                        "company_name": "RemoteCorp",
                        "candidate_required_location": "Worldwide",
                        "description": "<p>Python.</p>",
                        "url": "https://remotive.example/7",
                    }
                ]
            },
        )
    )
    with httpx.Client() as client:
        result = facade.ingest_aggregator("remotive", client=client)
    assert result.upserted == 1
    assert facade.top_jobs()[0]["remote"] is True


def test_ingest_aggregator_adzuna_requires_keys(temp_db, monkeypatch):
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    monkeypatch.delenv("ADZUNA_APP_KEY", raising=False)
    with pytest.raises(ValueError, match="ADZUNA_APP_ID"):
        facade.ingest_aggregator("adzuna")


def test_ingest_aggregator_unsupported(temp_db):
    with pytest.raises(ValueError, match="Unsupported aggregator"):
        facade.ingest_aggregator("linkedin")


# --- Boards added 2026-08-27 ------------------------------------------------ #


def test_provider_lists_cover_the_new_sources(temp_db):
    assert set(facade.aggregator_providers()) == {
        "adzuna",
        "arbeitnow",
        "himalayas",
        "jobicy",
        "remoteok",
        "remotive",
        "themuse",
    }
    assert set(facade.ats_providers()) == {
        "greenhouse",
        "lever",
        "ashby",
        "smartrecruiters",
        "recruitee",
        "workable",
    }


@respx.mock
def test_ingest_aggregator_keyless_board_needs_no_credentials(temp_db, monkeypatch):
    """A keyless board must work with a completely bare environment."""
    for var in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "THEMUSE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    respx.get("https://remoteok.com/api").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"legal": "attribution notice", "last_updated": 1},
                {
                    "id": "42",
                    "position": "Platform Engineer",
                    "company": "Acme",
                    "location": "Worldwide",
                    "description": "<p>Run the platform.</p>",
                    "url": "https://remoteOK.com/remote-jobs/42",
                    "date": "2026-08-25T18:50:43+00:00",
                },
            ],
        )
    )
    with httpx.Client() as client:
        result = facade.ingest_aggregator("remoteok", client=client)
    assert result.fetched == 1  # the legal element is not a job
    assert result.upserted == 1
    assert facade.top_jobs()[0]["title"] == "Platform Engineer"


@respx.mock
def test_ingest_aggregator_maps_keywords_per_provider(temp_db):
    """The UI passes a provider-neutral ``keywords``; the facade owns the
    per-API parameter name so app.py holds no provider logic."""
    route = respx.get(url__regex=r"https://jobicy\.com/api/v2/remote-jobs.*").mock(
        return_value=httpx.Response(200, json={"jobs": []})
    )
    with httpx.Client() as client:
        facade.ingest_aggregator("jobicy", client=client, keywords="python")
    assert "tag=python" in str(route.calls.last.request.url)


@respx.mock
def test_ingest_aggregator_drops_keywords_for_unsearchable_boards(temp_db):
    """Arbeitnow has no server-side search, so a keyword must not be smuggled
    into the query string as a parameter the API would silently ignore."""
    assert facade.aggregator_supports_keywords("arbeitnow") is False
    route = respx.get(
        url__regex=r"https://www\.arbeitnow\.com/api/job-board-api.*"
    ).mock(return_value=httpx.Response(200, json={"data": []}))
    with httpx.Client() as client:
        facade.ingest_aggregator("arbeitnow", client=client, keywords="python")
    assert "python" not in str(route.calls.last.request.url)


def test_attribution_notice_is_present_for_contractual_sources(temp_db):
    assert "RemoteOK" in facade.attribution_notice("remoteok")
    assert facade.attribution_notice("remotive")
    assert facade.attribution_notice("adzuna") is None


@respx.mock
def test_ingest_ats_supports_a_new_company_board(temp_db):
    respx.get(
        url__regex=r"https://apply\.workable\.com/api/v1/widget/accounts/enfos-inc.*"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "name": "ENFOS, Inc.",
                "jobs": [
                    {
                        "title": "Senior Software Engineer",
                        "shortcode": "77DF64C44E",
                        "telecommuting": True,
                        "url": "https://apply.workable.com/j/77DF64C44E",
                        "published_on": "2026-04-25",
                        "country": "United States",
                        "city": "Chicago",
                        "state": "Illinois",
                        "description": "<p>Scale the backend.</p>",
                    }
                ],
            },
        )
    )
    with httpx.Client() as client:
        result = facade.ingest_ats("workable", "enfos-inc", client=client)
    assert result.upserted == 1
    top = facade.top_jobs()[0]
    assert top["title"] == "Senior Software Engineer"
    assert top["remote"] is True


# --------------------------------------------------------------------------- #
# Enrichment + filters via the facade
# --------------------------------------------------------------------------- #


@respx.mock
def test_refresh_matches_links_company_and_leaves_unknown_unset(temp_db):
    """With no real datasets present, enrichment must report unknown, not False."""
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "ML Engineer",
                        "location": {"name": "Remote"},
                        "absolute_url": "u1",
                        "content": "Python",
                    }
                ]
            },
        )
    )
    with httpx.Client() as client:
        facade.ingest_ats("greenhouse", "stripe", "Stripe", client=client)

    facade.refresh_matches(_cv())
    job = facade.top_jobs()[0]
    # Ghost score is computed locally, so it is always available.
    assert job["ghost_score"] is not None
    # No sponsor/company dataset shipped -> these must be unknown, never False.
    assert job["sponsors_visa"] is None
    assert job["glassdoor_rating"] is None
    assert job["had_layoffs"] is None


@respx.mock
def test_visa_filter_requires_a_dataset(temp_db):
    """Filtering by sponsorship with no dataset must return nothing, not lie."""
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "ML Engineer",
                        "location": {"name": "Remote"},
                        "absolute_url": "u1",
                        "content": "Python",
                    }
                ]
            },
        )
    )
    with httpx.Client() as client:
        facade.ingest_ats("greenhouse", "stripe", "Stripe", client=client)
    facade.refresh_matches(_cv())

    status = facade.data_status()
    assert status["visa_dataset_loaded"] is False
    # The job exists unfiltered, but cannot be claimed as a sponsor.
    assert len(facade.top_jobs()) == 1
    assert facade.top_jobs(sponsors_visa_only=True) == []


def test_data_status_reports_capabilities(temp_db):
    status = facade.data_status()
    assert status["visa_dataset_loaded"] is False
    assert status["company_dataset_loaded"] is False
    assert "embedder" in status
    # Semantic embeddings are optional; the flag must reflect reality.
    assert isinstance(status["semantic_embeddings"], bool)


@respx.mock
def test_top_jobs_filters(temp_db):
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "Senior Python Engineer",
                        "location": {"name": "Remote"},
                        "absolute_url": "u1",
                        "content": "Python " * 60,
                    },
                    {
                        "id": 2,
                        "title": "New Grad Software Engineer",
                        "location": {"name": "NYC"},
                        "absolute_url": "u2",
                        "content": "Entry level " * 60,
                    },
                    {
                        "id": 3,
                        "title": "Engineering Intern",
                        "location": {"name": "NYC"},
                        "absolute_url": "u3",
                        "content": "Internship " * 60,
                    },
                ]
            },
        )
    )
    with httpx.Client() as client:
        facade.ingest_ats("greenhouse", "acme", "Acme", client=client)
    facade.refresh_matches(_cv())

    assert len(facade.top_jobs()) == 3
    remote = facade.top_jobs(remote_only=True)
    assert len(remote) == 1 and remote[0]["remote"] is True

    grads = facade.top_jobs(new_grad_only=True)
    assert [j["title"] for j in grads] == ["New Grad Software Engineer"]

    interns = facade.top_jobs(internships_only=True)
    assert [j["title"] for j in interns] == ["Engineering Intern"]

    # Acme is not in the visa sample -> filtered out entirely.
    assert facade.top_jobs(sponsors_visa_only=True) == []

    # A min-score above every score removes everything.
    assert facade.top_jobs(min_score=101) == []


# --------------------------------------------------------------------------- #
# Digest + interview prep
# --------------------------------------------------------------------------- #


@respx.mock
def test_digest_markdown_and_rss(temp_db):
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "ML Engineer",
                        "location": {"name": "Remote"},
                        "absolute_url": "https://x.example/1",
                        "content": "Python",
                    }
                ]
            },
        )
    )
    with httpx.Client() as client:
        facade.ingest_ats("greenhouse", "stripe", "Stripe", client=client)
    facade.refresh_matches(_cv())

    md = facade.digest_markdown()
    assert "ML Engineer" in md and "CareerAgent digest" in md

    rss = facade.digest_rss()
    assert rss.startswith("<?xml") and "ML Engineer" in rss


def test_interview_questions_from_job():
    from core.models import JobPosting

    job = JobPosting(
        title="ML Engineer",
        company="Acme",
        tech_stack=["PyTorch"],
        requirements=["Ship models to production"],
    )
    qs = facade.interview_questions(job, limit=6)
    assert any("PyTorch" in q for q in qs)
    assert any("production" in q for q in qs)
    assert len(qs) <= 6


# --------------------------------------------------------------------------- #
# Careers-URL discovery (API-first, JSON-LD fallback)
# --------------------------------------------------------------------------- #


@respx.mock
def test_discover_from_url_detects_ats(temp_db):
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "ML Engineer",
                        "location": {"name": "Remote"},
                        "absolute_url": "u1",
                        "content": "ML",
                    }
                ]
            },
        )
    )
    with httpx.Client() as client:
        result = facade.discover_from_url(
            "https://boards.greenhouse.io/stripe", client=client
        )
    assert result["method"] == "ats"
    assert result["ats_type"] == "greenhouse"
    assert result["stored"] == 1
    assert facade.top_jobs()[0]["title"] == "ML Engineer"


@respx.mock
def test_discover_from_url_falls_back_to_jsonld(temp_db):
    html = """
    <script type="application/ld+json">
    {"@type": "JobPosting", "title": "Platform Engineer",
     "hiringOrganization": {"name": "Indie Co"},
     "datePosted": "2026-06-01",
     "jobLocationType": "TELECOMMUTE",
     "description": "<p>Run the platform.</p>"}
    </script>
    """
    respx.get("https://indie.example/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://indie.example/careers").mock(
        return_value=httpx.Response(200, text=html)
    )
    with httpx.Client() as client:
        result = facade.discover_from_url(
            "https://indie.example/careers", client=client
        )
    assert result["method"] == "jsonld"
    assert result["stored"] == 1
    job = facade.top_jobs()[0]
    assert job["title"] == "Platform Engineer"
    assert job["remote"] is True


@respx.mock
def test_discover_from_url_reports_unsupported_ats(temp_db):
    result = facade.discover_from_url("https://acme.wd5.myworkdayjobs.com/External")
    assert result["method"] == "unsupported_ats"
    assert result["stored"] == 0
    assert result["errors"]


@respx.mock
def test_discover_from_url_honors_robots(temp_db):
    respx.get("https://blocked.example/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: *\nDisallow: /careers")
    )
    with httpx.Client() as client:
        result = facade.discover_from_url(
            "https://blocked.example/careers", client=client
        )
    assert result["stored"] == 0
    assert "robots.txt" in result["errors"][0]


@respx.mock
def test_discover_from_url_no_jsonld_found(temp_db):
    respx.get("https://plain.example/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://plain.example/jobs").mock(
        return_value=httpx.Response(200, text="<html><body>No data</body></html>")
    )
    with httpx.Client() as client:
        result = facade.discover_from_url("https://plain.example/jobs", client=client)
    assert result["stored"] == 0
    assert "JSON-LD" in result["errors"][0]


# --------------------------------------------------------------------------- #
# Resume tooling (no DB needed)
# --------------------------------------------------------------------------- #


def test_lint_resume_reports_severities():
    report = facade.lint_resume(_cv())
    assert report["ok"] is True  # name + email present
    assert isinstance(report["warnings"], list)

    bad = _cv()
    bad.email = None
    assert facade.lint_resume(bad)["ok"] is False
    assert any("email" in e.lower() for e in facade.lint_resume(bad)["errors"])


def test_lint_resume_flags_emoji_in_raw_text():
    report = facade.lint_resume(_cv(), raw_text="EXPERIENCE\nShipped it 🚀\n")
    assert report["ok"] is False
    assert any("emoji" in e.lower() for e in report["errors"])


def test_resume_pdf_and_markdown_and_json():
    cv = _cv()
    pdf = facade.resume_pdf(cv)
    assert pdf.startswith(b"%PDF") and len(pdf) > 500

    md = facade.resume_markdown(cv)
    assert "# Ada Lovelace" in md

    doc = facade.resume_json(cv)
    assert doc["basics"]["name"] == "Ada Lovelace"
    assert doc["work"][0]["name"] == "AI Co"


def test_tailor_for_job_is_truthful():
    from core.models import JobPosting

    cv = _cv()  # Python, PyTorch
    job = JobPosting(
        title="Rust Engineer",
        company="Acme",
        description="Rust systems work",
        tech_stack=["Rust", "PyTorch"],
    )
    result = facade.tailor_for_job(cv, job)
    tailored = result["profile"]
    # PyTorch is emphasized; Rust is reported as a gap, never invented.
    assert set(tailored.skills) == set(cv.skills)
    assert "rust" in result["gaps"]
    assert "PyTorch" in result["emphasized"]


@respx.mock
def test_blacklisted_company_disappears_from_discovery(temp_db):
    """Blacklisting must remove an employer from top_jobs, not just block saves.

    Regression guard for #11: the blacklist used to be consulted only by
    add_to_pipeline, so a rejected employer kept filling the discovery list.
    """
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "Python Engineer",
                        "location": {"name": "Remote"},
                        "absolute_url": "u1",
                        "content": "Python " * 60,
                    }
                ]
            },
        )
    )
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/globex/jobs?content=true"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 2,
                        "title": "Python Developer",
                        "location": {"name": "Remote"},
                        "absolute_url": "u2",
                        "content": "Python " * 60,
                    }
                ]
            },
        )
    )
    with httpx.Client() as client:
        facade.ingest_ats("greenhouse", "acme", "Acme Inc", client=client)
        facade.ingest_ats("greenhouse", "globex", "Globex", client=client)
    facade.refresh_matches(_cv())
    assert {j["company"] for j in facade.top_jobs()} == {"Acme Inc", "Globex"}

    # Blacklist by a differently-punctuated name: matching is on the
    # normalized name, so "Acme" must still hide the "Acme Inc" rows.
    facade.blacklist_company("Acme")
    assert [j["company"] for j in facade.top_jobs()] == ["Globex"]
    # Reported under the canonical stored name, not the string passed in:
    # link_companies() already created the row as "Acme Inc", and matching on
    # normalized_name reuses it rather than adding a near-duplicate.
    assert facade.blacklisted_companies() == ["Acme Inc"]

    facade.unblacklist_company("Acme")
    assert {j["company"] for j in facade.top_jobs()} == {"Acme Inc", "Globex"}
    assert facade.blacklisted_companies() == []


def _upsert_for(session, company: str):
    return JobRepository(session).upsert(
        JobPosting(title="Engineer", company=company), "fixture", "same-posting"
    )


def test_changed_employer_does_not_inherit_company_signals(temp_db):
    with facade.get_session() as session:
        companies = CompanyRepository(session)
        alpha_id = companies.get_or_create("Alpha", sponsors_visa=True).id
        assert _upsert_for(session, "Alpha").company_id is None
        assert facade.link_companies(session) == 1
    assert facade.top_jobs()[0]["sponsors_visa"] is True

    with facade.get_session() as session:
        _upsert_for(session, "Beta")
    # Even before the next refresh relinks it, the job must not show Alpha's data.
    (job,) = facade.top_jobs()
    assert (job["company"], job["sponsors_visa"]) == ("Beta", None)
    assert facade.top_jobs(sponsors_visa_only=True) == []

    with facade.get_session() as session:
        assert facade.link_companies(session) == 1
        row = _upsert_for(session, "Beta")
        linked = session.get(Company, row.company_id)
        assert linked is not None and linked.name == "Beta"
        alpha = session.get(Company, alpha_id)
        assert alpha is not None and alpha.sponsors_visa is True  # not deleted


def test_link_companies_repairs_stale_links_and_keeps_equivalent_names(temp_db):
    with facade.get_session() as session:
        row = _upsert_for(session, "Alpha Inc")
        assert facade.link_companies(session) == 1
        alpha_id = row.company_id
        row = _upsert_for(session, "ALPHA, Inc.")  # same employer, new spelling
        assert row.company_id == alpha_id
        assert facade.link_companies(session) == 0

        # What earlier versions left behind: a new name on the old link.
        row.company_name = "Beta"
        session.commit()
        assert facade.link_companies(session) == 1
        assert row.company_id != alpha_id
        assert facade.link_companies(session) == 0

        row.company_name = ""  # an unnamed employer has nobody's signals
        facade.link_companies(session)
        assert row.company_id is None


def test_hiding_an_employer_in_another_script_hides_only_that_one(temp_db):
    for company in ("トヨタ", "ソニー", "Acme"):
        facade.persist_manual_job(JobPosting(title="Engineer", company=company))
    facade.blacklist_company("トヨタ")
    assert {job["company"] for job in facade.top_jobs()} == {"ソニー", "Acme"}
    assert facade.blacklisted_companies() == ["トヨタ"]
    facade.unblacklist_company("トヨタ")
    assert len(facade.top_jobs()) == 3


def test_links_to_the_row_other_scripts_shared_correct_themselves(temp_db):
    ids = [
        facade.persist_manual_job(JobPosting(title="Engineer", company=company))
        for company in ("トヨタ", "ソニー")
    ]
    with facade.get_session() as session:
        shared = Company(name="トヨタ", normalized_name="", sponsors_visa=True)
        session.add(shared)
        session.flush()
        shared_id = shared.id
        for job_id in ids:
            JobRepository(session).get(job_id).company_id = shared_id

    with facade.get_session() as session:
        assert facade.link_companies(session) == 2
        linked = [
            session.get(Company, JobRepository(session).get(job_id).company_id)
            for job_id in ids
        ]
        assert [company.name for company in linked] == ["トヨタ", "ソニー"]
        assert [company.sponsors_visa for company in linked] == [None, None]
        assert session.get(Company, shared_id) is not None  # nothing is deleted
        assert facade.link_companies(session) == 0


# --------------------------------------------------------------------------- #
# Follow-up reminders + the autofill handoff
#
# TrackingService has had due_followups()/snooze_followup() since Phase 6, but
# nothing exposed them through the facade -- so the reminder feature was
# unreachable from the UI. These pin the wiring shut.
# --------------------------------------------------------------------------- #


def _seed_application(url: str = "https://boards.greenhouse.io/stripe/jobs/1"):
    """Ingest one job and track it. Returns the application id."""
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "ML Engineer",
                        "location": {"name": "Remote"},
                        "absolute_url": url,
                        "content": "ML",
                    }
                ]
            },
        )
    )
    with httpx.Client() as client:
        facade.ingest_ats("greenhouse", "stripe", "Stripe", client=client)
    job = facade.top_jobs()[0]
    return facade.add_to_pipeline(job["id"])["application_id"]


def _shift_follow_up(application_id: int, days: int) -> None:
    """Move an application's follow-up date by ``days`` (negative = overdue)."""
    from datetime import timedelta

    from core.db import get_session
    from core.db.tables import ApplicationRow

    with get_session() as session:
        row = session.get(ApplicationRow, application_id)
        assert row is not None
        assert row.next_follow_up_at is not None
        row.next_follow_up_at = row.next_follow_up_at + timedelta(days=days)
        session.add(row)


@respx.mock
def test_due_followups_is_empty_until_applied_and_due(temp_db):
    app_id = _seed_application()

    # Saved but not applied: no follow-up date exists yet.
    assert facade.due_followups() == []

    facade.advance_application(app_id, "applied")
    # Applied sets the date a week out, so nothing is due yet.
    assert facade.due_followups() == []

    _shift_follow_up(app_id, -8)
    due = facade.due_followups()
    assert len(due) == 1
    card = due[0]
    assert card["application_id"] == app_id
    assert card["overdue"] is True
    assert card["days_until_follow_up"] < 0
    assert card["days_since_applied"] == 0
    # The posting URL is what makes the card actionable -- it is where the
    # autofill extension runs.
    assert card["url"] == "https://boards.greenhouse.io/stripe/jobs/1"


@respx.mock
def test_snooze_followup_clears_it_from_the_due_list(temp_db):
    app_id = _seed_application()
    facade.advance_application(app_id, "applied")
    _shift_follow_up(app_id, -8)
    assert len(facade.due_followups()) == 1

    res = facade.snooze_followup(app_id, days=7)
    assert res["ok"] is True
    assert facade.due_followups() == []

    assert facade.snooze_followup(9999, days=1)["ok"] is False


@respx.mock
def test_snooze_moves_a_long_overdue_reminder_into_the_future(temp_db):
    """Issue #69: the delay was added to the stale date, so it stayed overdue."""
    app_id = _seed_application()
    facade.advance_application(app_id, "applied")
    _shift_follow_up(app_id, -17)
    assert facade.due_followups()[0]["days_until_follow_up"] <= -10

    res = facade.snooze_followup(app_id, days=3)
    assert res["ok"] is True
    assert facade.due_followups() == []
    card = facade.pipeline_board()["applied"][0]
    assert card["next_follow_up"] == res["next_follow_up"]
    assert card["days_until_follow_up"] == 2  # 3 days less the moments since


@respx.mock
def test_snooze_reports_an_invalid_day_count_and_keeps_the_reminder(temp_db):
    app_id = _seed_application()
    facade.advance_application(app_id, "applied")
    _shift_follow_up(app_id, -8)
    before = facade.due_followups()[0]["next_follow_up"]
    for days in (0, -1, 10_000):
        res = facade.snooze_followup(app_id, days=days)
        assert res["ok"] is False
        assert "1 to 365" in res["error"]
    assert facade.due_followups()[0]["next_follow_up"] == before


@respx.mock
def test_offer_card_shows_no_follow_up(temp_db):
    """The board card at OFFER must not say "due in Nd" -- even for a row
    whose stale date predates the tracking fix."""
    from core.db import get_session
    from core.db.tables import ApplicationRow

    app_id = _seed_application()
    for status in ("applied", "screening", "interview", "offer"):
        assert facade.advance_application(app_id, status)["ok"] is True
    card = facade.pipeline_board()["offer"][0]
    assert card["next_follow_up"] is None
    assert card["days_until_follow_up"] is None
    assert card["overdue"] is False

    # Legacy row: terminal status but a date left behind.
    with get_session() as session:
        row = session.get(ApplicationRow, app_id)
        row.next_follow_up_at = row.applied_at
        session.add(row)
    card = facade.pipeline_board()["offer"][0]
    assert card["next_follow_up"] is None
    assert card["days_until_follow_up"] is None
    assert facade.due_followups() == []


@respx.mock
def test_rejecting_an_overdue_application_stops_the_reminder(temp_db):
    app_id = _seed_application()
    facade.advance_application(app_id, "applied")
    _shift_follow_up(app_id, -8)
    assert len(facade.due_followups()) == 1

    facade.advance_application(app_id, "rejected")
    assert facade.due_followups() == []


@respx.mock
def test_application_notes_round_trip(temp_db):
    app_id = _seed_application()
    assert facade.set_application_notes(app_id, "Referred by Grace")["ok"] is True

    card = facade.pipeline_board()["saved"][0]
    assert card["notes"] == "Referred by Grace"
    assert card["status"] == "saved"
    assert card["applied_at"] is None
    assert card["overdue"] is False

    assert facade.set_application_notes(9999, "x")["ok"] is False


def test_extension_profile_maps_cv_to_the_autofill_field_names():
    profile = facade.extension_profile(
        CVProfile(
            name="Ada Lovelace",
            email="ada@example.com",
            phone="+44 20 7946 0958",
            linkedin="https://linkedin.com/in/ada",
            github="https://github.com/ada",
        )
    )
    # Keys must match extension/src/field_mapping.js exactly.
    assert set(profile) == {
        "fullName",
        "email",
        "phone",
        "linkedin",
        "github",
        "portfolio",
        "location",
    }
    assert profile["fullName"] == "Ada Lovelace"
    assert profile["github"] == "https://github.com/ada"
    # Absent CV fields become empty strings, never None -- the popup writes
    # them straight into text inputs.
    assert profile["portfolio"] == ""
    assert profile["location"] == ""
    assert all(isinstance(v, str) for v in profile.values())


@respx.mock
def test_funnel_reports_stage_conversion_rates(temp_db):
    """Funnel.conversion() existed since Phase 10 but nothing called it."""
    app_id = _seed_application()
    facade.advance_application(app_id, "applied")
    facade.advance_application(app_id, "screening")

    f = facade.funnel()
    assert f["conversion"]["applied_to_screening"] == 1.0
    # Reached screening but not interview.
    assert f["conversion"]["screening_to_interview"] == 0.0
    # No division by zero when a stage was never reached.
    assert f["conversion"]["interview_to_offer"] == 0.0


@respx.mock
def test_export_all_data_includes_pipeline_notes_and_cv(temp_db, tmp_path):
    """Real-user repro: "Export All Data" held only job-posting JSON. It must
    carry the user's own pipeline (with notes) and saved CV, readable."""
    import json
    from zipfile import ZipFile

    from core.storage import LocalStorage

    cv_id = facade.persist_cv(_cv())
    app_id = _seed_application()
    facade.advance_application(app_id, "applied")
    facade.set_application_notes(app_id, "Spoke to Sam, chase Friday")

    storage = LocalStorage(str(tmp_path / "data"))
    with ZipFile(facade.export_all_data(storage)) as archive:
        names = set(archive.namelist())
        apps = json.loads(archive.read("pipeline/applications.json"))
        cv = json.loads(archive.read(f"cv_profiles/saved_cv_{cv_id}.json"))
    assert apps[0]["notes"] == "Spoke to Sam, chase Friday"
    assert apps[0]["status"] == "applied"
    assert apps[0]["company"] == "Stripe"
    assert cv["skills"] == _cv().skills
    assert "README.txt" in names


def test_export_links_each_application_to_its_saved_cv(temp_db, tmp_path):
    """Issue #71: with several saved CVs the ZIP lost which one was used."""
    import json
    from zipfile import ZipFile

    from sqlmodel import select

    from core.db import get_session
    from core.db.tables import ApplicationRow, CVProfileRow
    from core.storage import LocalStorage

    backend = facade.persist_cv(CVProfile(name="Backend CV", skills=["Python"]))
    data = facade.persist_cv(CVProfile(name="Data CV", skills=["SQL"]))
    linked = {}
    for title, cv_id in (("Backend", backend), ("Data", data), ("No CV", None)):
        job_id = facade.persist_manual_job(JobPosting(title=title, company="Example"))
        app_id = facade.add_to_pipeline(job_id, cv_id)["application_id"]
        linked[app_id] = cv_id

    with ZipFile(
        facade.export_all_data(LocalStorage(str(tmp_path / "data")))
    ) as archive:
        names = set(archive.namelist())
        apps = json.loads(archive.read("pipeline/applications.json"))
        cvs = {
            cv_id: json.loads(archive.read(f"cv_profiles/saved_cv_{cv_id}.json"))
            for cv_id in (backend, data)
        }
    assert {a["application_id"]: a["cv_profile_id"] for a in apps} == linked
    assert set(apps[0]) == {
        "application_id",
        "cv_profile_id",
        "title",
        "company",
        "location",
        "url",
        "status",
        "notes",
        "applied_at",
        "next_follow_up",
        "created_at",
        "updated_at",
    }
    assert cvs[backend]["name"] == "Backend CV" and cvs[data]["name"] == "Data CV"
    assert "README.txt" in names

    # Exporting reads the database; it does not change what is stored there.
    with get_session() as session:
        assert {
            row.id: row.cv_profile_id for row in session.exec(select(ApplicationRow))
        } == linked
        assert session.get(CVProfileRow, backend).payload


@pytest.mark.parametrize("address", ["", "   ", "hm@example", "not an address"])
def test_an_opt_out_needs_a_usable_address(temp_db, address):
    """A typo would be stored as a hash that never matches anyone."""
    with pytest.raises(ValueError, match="valid email address"):
        facade.record_opt_out(address)
