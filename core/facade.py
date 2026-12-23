"""
UI facade: the single entry point the Streamlit layer calls into.

Keeps business logic out of ``app.py`` (per CLAUDE.md). Each DB-backed function
opens its own short-lived session (a unit of work) and returns plain
dicts/values -- never detached ORM objects -- so the UI never touches the
session or the schema directly.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from itertools import pairwise
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, text
from sqlmodel import col, select

from .alerting import Digest, build_digest
from .analytics import compute_funnel, generate_interview_questions
from .analytics import interview_prep_note as _interview_prep_note
from .apply import answer_preview, build_answers, resolve_apply_url, resume_attachment
from .candidate import CandidateProfile, compute_completeness
from .contact_finder import create_manual_contact as _create_manual_contact
from .contact_finder import generate_contact_patterns as _generate_contact_patterns
from .contact_finder import merge_contacts as _merge_contacts
from .db import get_session, init_db
from .db.repository import (
    ApplicationRepository,
    CompanyRepository,
    CVRepository,
    DraftRepository,
    JobRepository,
    row_to_job,
)
from .db.tables import ApplicationStatus, Company, CVProfileRow
from .enrichment import (
    CompanyEnricher,
    GhostAnnotator,
    SalaryEnricher,
    VisaSponsorFilter,
    exclude_ghosts,
    filter_by_min_score,
    filter_remote,
    is_internship,
    is_new_grad,
    matches_words,
)
from .fetching import PoliteFetcher, RobotsDisallowed, detect, extract_jsonld_jobs
from .ingestion import (
    ATTRIBUTION,
    AdzunaSource,
    ArbeitnowSource,
    AshbySource,
    GreenhouseSource,
    HimalayasSource,
    IngestionResult,
    IngestionService,
    JobicySource,
    JobSource,
    LeverSource,
    RecruiteeSource,
    RemoteOKSource,
    RemotiveSource,
    SmartRecruitersSource,
    TheMuseSource,
    WorkableSource,
)
from .matching import (
    DedupService,
    ScoringService,
    cv_fingerprint,
    get_embedder,
    rank_jobs,
    stale_scores,
)
from .models import ContactCandidate, CVProfile, EmailDraft, JobPosting
from .normalize import (
    compute_dedup_key,
    ensure_utc,
    normalize_company_name,
    utc_now,
)
from .outreach import (
    ComplianceConfig,
    LIARecord,
    OutreachService,
    SendDecision,
    verify_email,
)
from .presentation import application_details_problem
from .resume import generate_cover_letter as _generate_cover_letter
from .resume import lint as ats_lint
from .resume import (
    render_latex,
    render_latex_project,
    render_markdown,
    render_pdf,
    tailor_resume,
    to_json_resume,
)
from .resume.assessment import assess_resume as _assess_resume
from .resume.builder import build_cv_profile as _build_cv_profile
from .storage import LocalStorage
from .tracking import (
    BlacklistedCompanyError,
    DuplicateApplicationError,
    InvalidTransition,
    TrackingService,
    follow_up_applies,
)


def create_manual_contact(name: str, email: str, role: str = "") -> ContactCandidate:
    """Validate a supplied contact without a DNS or search request."""
    return _create_manual_contact(name, email, role)


def generate_contact_patterns(
    first_name: str, last_name: str, domain: str
) -> list[ContactCandidate]:
    """Generate unverified guesses for a domain explicitly supplied by the user."""
    return _generate_contact_patterns(first_name, last_name, domain)


def merge_contacts(
    existing: list[ContactCandidate], incoming: list[ContactCandidate]
) -> list[ContactCandidate]:
    """Append new identities without replacing the user's existing contacts."""
    return _merge_contacts(existing, incoming)


_ATS_SOURCES: dict[str, Callable[[str, str], JobSource]] = {
    "greenhouse": GreenhouseSource,
    "lever": LeverSource,
    "ashby": AshbySource,
    "smartrecruiters": SmartRecruitersSource,
    "recruitee": RecruiteeSource,
    "workable": WorkableSource,
}

#: Aggregator/board providers that need no credentials at all.
_KEYLESS_AGGREGATORS: dict[str, Callable[[], JobSource]] = {
    "remotive": RemotiveSource,
    "arbeitnow": ArbeitnowSource,
    "jobicy": JobicySource,
    "remoteok": RemoteOKSource,
    "himalayas": HimalayasSource,
}


def init_persistence() -> None:
    """Ensure the schema exists and is current. Cheap to call before any work."""
    init_db()


# --------------------------------------------------------------------------- #
# Deliberate local workspace recovery
# --------------------------------------------------------------------------- #


def workspace_job_key(job: JobPosting) -> str:
    from .workspace import job_reference_key

    return job_reference_key(job)


def save_workspace(storage: LocalStorage, state: dict[str, Any]) -> None:
    """Persist references to existing source jobs and bounded encrypted UI choices."""
    from .workspace import WorkspaceSnapshot
    from .workspace import save_workspace as save_snapshot

    jobs = state.get("selected_jobs", [])
    if len(jobs) > 200:
        raise ValueError("Too many selected jobs to save in one workspace.")
    references = state.get("selected_job_refs", {})
    selected_ids: list[int] = []
    if jobs:
        with get_session() as session:
            repository = JobRepository(session)
            rows = None
            for job in jobs:
                job_id = references.get(workspace_job_key(job))
                if job_id is not None:
                    if (
                        type(job_id) is not int
                        or job_id <= 0
                        or repository.get(job_id) is None
                    ):
                        raise ValueError("A selected job reference is no longer valid.")
                else:
                    # Compatibility with pre-recovery sessions: never substitute a
                    # similarly titled posting or a stale duplicate's source facts.
                    if rows is None:
                        rows = repository.list(include_duplicates=True)
                    matches = [row for row in rows if row_to_job(row) == job]
                    if not matches:
                        raise ValueError(
                            "A selected job must be saved in the database first."
                        )
                    job_id = matches[0].id
                    assert job_id is not None
                if job_id not in selected_ids:
                    selected_ids.append(job_id)
    contacts = {
        company: [contact.model_dump() for contact in values]
        for company, values in state.get("found_contacts", {}).items()
    }
    snapshot = WorkspaceSnapshot.model_validate(
        {
            "cv_id": state.get("cv_id"),
            "selected_job_ids": selected_ids,
            "found_contacts": contacts,
            "preferences": state.get("preferences"),
            "page": state.get("page", "onboarding"),
        }
    )
    save_snapshot(storage, snapshot)


def restore_workspace(storage: LocalStorage) -> dict[str, Any] | None:
    """Rebuild narrow UI state once; never invoke models, matching or network."""
    from .workspace import load_workspace

    snapshot = load_workspace(storage)
    if snapshot is None:
        return None
    notices = []
    jobs = []
    references = {}
    cv = None
    cv_id = snapshot.cv_id
    with get_session() as session:
        job_repo = JobRepository(session)
        for job_id in snapshot.selected_job_ids:
            row = job_repo.get(job_id)
            if row is None:
                notices.append("A saved selected job is no longer in the database.")
            else:
                job = row_to_job(row)
                jobs.append(job)
                references[workspace_job_key(job)] = job_id
        if cv_id is not None:
            cv = CVRepository(session).get(cv_id)
            if cv is None:
                notices.append(
                    "The last active CV is no longer in the database. Choose a saved CV or create one."
                )
                cv_id = None
    state: dict[str, Any] = {
        "cv_id": cv_id,
        "cv_profile": cv,
        "selected_jobs": jobs,
        "selected_job_refs": references,
        "found_contacts": {
            company: [
                ContactCandidate.model_validate(contact.model_dump())
                for contact in contacts
            ]
            for company, contacts in snapshot.found_contacts.items()
        },
        "page": snapshot.page,
    }
    if snapshot.preferences is not None:
        state["preferences"] = snapshot.preferences.model_dump()
    return {"state": state, "notices": list(dict.fromkeys(notices))}


def reset_workspace(storage: LocalStorage) -> str | None:
    from .workspace import reset_workspace as reset_snapshot

    return reset_snapshot(storage)


# --------------------------------------------------------------------------- #
# CV
# --------------------------------------------------------------------------- #


def persist_cv(profile: CVProfile) -> int:
    init_persistence()
    with get_session() as session:
        row = CVRepository(session).save(profile)
        assert row.id is not None  # save flushes the inserted row
        return row.id


def load_cv(cv_id: int) -> CVProfile | None:
    with get_session() as session:
        return CVRepository(session).get(cv_id)


def saved_cv_profiles(limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
    """One page of local profiles, newest first, without decrypting any CV.

    Pages are stable: equal save times fall back to the row id.
    """
    if not 1 <= limit <= 100:
        raise ValueError("Profile limit must be between 1 and 100.")
    if offset < 0:
        raise ValueError("Profile offset must not be negative.")
    init_persistence()
    with get_session() as session:
        rows = session.exec(
            select(CVProfileRow.id, CVProfileRow.name, CVProfileRow.created_at)
            .where(col(CVProfileRow.payload).is_not(None))
            .order_by(col(CVProfileRow.created_at).desc(), col(CVProfileRow.id).desc())
            .offset(offset)
            .limit(limit)
        ).all()
        # ``saved_label`` is for people; ``created_at`` stays ISO for machines.
        return [
            {
                "id": cv_id,
                "name": name,
                "created_at": created_at.isoformat(),
                "saved_label": created_at.strftime("%d %b %Y, %H:%M UTC"),
            }
            for cv_id, name, created_at in rows
        ]


def saved_cv_count() -> int:
    """How many saved CVs :func:`saved_cv_profiles` can page through."""
    init_persistence()
    with get_session() as session:
        return session.exec(
            select(func.count())
            .select_from(CVProfileRow)
            .where(col(CVProfileRow.payload).is_not(None))
        ).one()


def save_candidate_profile(
    cv_id: int, candidate: CandidateProfile | dict[str, Any]
) -> dict[str, Any]:
    """Store the application answers for a saved CV (encrypted at rest).

    Accepts the model or the plain dict a UI form produces; a dict is
    validated first, so a bad value is reported rather than stored.
    """
    try:
        profile = CandidateProfile.model_validate(
            candidate.model_dump()
            if isinstance(candidate, CandidateProfile)
            else candidate
        )
    except ValidationError as exc:
        return {"ok": False, "error": _validation_message(exc)}
    init_persistence()
    with get_session() as session:
        if not CVRepository(session).save_candidate(cv_id, profile):
            return {"ok": False, "error": "saved CV not found"}
    return {"ok": True, "cv_id": cv_id}


def load_candidate_profile(cv_id: int) -> CandidateProfile | None:
    """The answers saved for a CV; all-unknown if none yet, None if no CV."""
    init_persistence()
    with get_session() as session:
        return CVRepository(session).get_candidate(cv_id)


def application_details_preview(
    candidate: CandidateProfile | dict[str, Any],
) -> dict[str, Any]:
    """Validate editor data and show the exact answers a download will contain.

    The source distinguishes an explicit expected-pay target from the saved
    minimum fallback. No value is inferred, rounded or converted.
    """
    profile = CandidateProfile.model_validate(
        candidate.model_dump() if isinstance(candidate, CandidateProfile) else candidate
    )
    return answer_preview(profile)


def profile_completeness(
    cv: CVProfile, candidate: CandidateProfile | None = None
) -> dict[str, Any]:
    """Weighted completeness of CV + answers, with what each gap costs.

    ``{"percent", "items", "missing", "next_best_action"}``; every item is
    ``{"key", "label", "done", "weight", "why", "section"}`` and ``missing``
    is ordered most valuable first.
    """
    return compute_completeness(cv, candidate).to_dict()


def _validation_message(exc: ValidationError) -> str:
    return application_details_problem(exc.errors())


def job_for_drafting(job_id: int) -> JobPosting | None:
    """Load a persisted API job using the same domain model as pasted jobs."""
    with get_session() as session:
        row = JobRepository(session).get(job_id)
        return row_to_job(row) if row is not None else None


def persist_manual_job(job: JobPosting) -> int:
    """Keep user-selected/pasted jobs in the same pipeline as API postings."""
    init_persistence()
    source_id = job.url or compute_dedup_key(job.title, job.company, job.location)
    with get_session() as session:
        row = JobRepository(session).upsert(job, source="manual", source_id=source_id)
        assert row.id is not None  # upsert flushes the inserted row
        return row.id


# --------------------------------------------------------------------------- #
# Ingestion + matching
# --------------------------------------------------------------------------- #


def ats_providers() -> list[str]:
    """Every company-board ATS ``ingest_ats`` accepts."""
    return list(_ATS_SOURCES)


def ingest_ats(
    ats_type: str,
    slug: str,
    company_name: str | None = None,
    client=None,
    **params: Any,
) -> IngestionResult:
    """Pull a company's jobs from its ATS public API into the DB."""
    init_persistence()
    source_cls = _ATS_SOURCES.get(ats_type)
    if source_cls is None:
        raise ValueError(f"Unsupported ATS: {ats_type}")
    source = source_cls(slug, company_name or slug)
    with get_session() as session:
        return IngestionService(session).ingest(source, client=client, **params)


def link_companies(session) -> int:
    """Ensure every job points at the Company row of its own employer.

    Ingestion stores the company *name* on the job; enrichment (visa,
    Glassdoor, layoffs) lives on ``Company``. This backfills the link so the
    two can be joined per job, and corrects a link left over from an earlier
    employer name. Company rows are never deleted. Returns the links set.
    """
    repo = JobRepository(session)
    companies = CompanyRepository(session)
    names = {c.id: c.normalized_name for c in session.exec(select(Company)).all()}
    linked = 0
    for row in repo.list(include_duplicates=True):
        if not row.company_name:
            row.company_id = None
            continue
        if row.company_id is not None and names.get(
            row.company_id
        ) == normalize_company_name(row.company_name):
            continue
        row.company_id = companies.get_or_create(row.company_name).id
        session.add(row)
        linked += 1
    session.flush()
    return linked


#: Provider -> the query parameter it calls its free-text keyword search.
#: Providers absent from this map are plain reverse-chronological feeds with
#: no server-side search (verified live 2026-08-27), so a keyword is dropped
#: rather than silently sent as a parameter the API ignores.
_KEYWORD_PARAM = {
    "adzuna": "what",
    "themuse": "category",
    "remotive": "search",
    "jobicy": "tag",
    "himalayas": "q",
}


_PROVIDER_LABELS = {
    "remotive": "Remotive",
    "arbeitnow": "Arbeitnow",
    "jobicy": "Jobicy",
    "remoteok": "RemoteOK",
    "himalayas": "Himalayas",
    "themuse": "The Muse",
    "adzuna": "Adzuna (needs a free API key)",
}


def aggregator_providers() -> list[str]:
    """Every aggregator/board provider ``ingest_aggregator`` accepts.

    The first entry is what a new user searches by default, so boards that
    work without setup come first and Adzuna, which requires a key, last.
    """
    return [*_KEYLESS_AGGREGATORS, "themuse", "adzuna"]


def provider_label(provider: str) -> str:
    """The board's own name for a provider id, or the id if it has none."""
    return _PROVIDER_LABELS.get(provider.lower(), provider)


def aggregator_supports_keywords(provider: str) -> bool:
    """Whether this provider can filter server-side on a keyword."""
    return provider.lower() in _KEYWORD_PARAM


def attribution_notice(provider: str) -> str | None:
    """The attribution text the UI must display for this source, if any."""
    return ATTRIBUTION.get(provider.lower())


def ingest_aggregator(
    provider: str,
    client=None,
    keywords: str = "",
    **params: Any,
) -> IngestionResult:
    """Pull jobs from an aggregator or public job board.

    ``remotive``, ``arbeitnow``, ``jobicy``, ``remoteok`` and ``himalayas``
    need no credentials. ``adzuna`` requires ADZUNA_APP_ID / ADZUNA_APP_KEY
    and ``themuse`` optionally uses THEMUSE_API_KEY (a key raises the rate
    limit); both are read from the environment.

    ``keywords`` is the provider-neutral search term -- it is mapped onto
    whatever each API names that parameter, so callers (the UI) never have to
    know. Providers with no server-side search ignore it.
    """
    import os

    init_persistence()
    provider = provider.lower()
    keyless = _KEYLESS_AGGREGATORS.get(provider)
    if keyless is not None:
        source = keyless()
    elif provider == "themuse":
        source = TheMuseSource(api_key=os.environ.get("THEMUSE_API_KEY"))
    elif provider == "adzuna":
        app_id = os.environ.get("ADZUNA_APP_ID")
        app_key = os.environ.get("ADZUNA_APP_KEY")
        if not app_id or not app_key:
            raise ValueError(
                "Adzuna needs ADZUNA_APP_ID and ADZUNA_APP_KEY in the environment."
            )
        source = AdzunaSource(app_id, app_key, country=params.pop("country", "gb"))
    else:
        raise ValueError(f"Unsupported aggregator: {provider}")

    keyword_param = _KEYWORD_PARAM.get(provider)
    if keywords and keyword_param:
        params.setdefault(keyword_param, keywords)

    with get_session() as session:
        return IngestionService(session).ingest(source, client=client, **params)


def blacklist_company(name: str) -> None:
    """Blacklist an employer: hide its jobs and refuse new applications.

    ``top_jobs`` filters on this, so the effect is immediate in discovery --
    blacklisting is not merely a save-time guard.
    """
    init_persistence()
    with get_session() as session:
        TrackingService(session).blacklist_company(name)


def unblacklist_company(name: str) -> None:
    """Undo :func:`blacklist_company`; the employer reappears in discovery."""
    init_persistence()
    with get_session() as session:
        CompanyRepository(session).get_or_create(name, blacklisted=False)


def blacklisted_companies() -> list[str]:
    """Every blacklisted employer, by display name."""
    init_persistence()
    with get_session() as session:
        rows = session.exec(select(Company).where(Company.blacklisted)).all()
        return sorted(c.name for c in rows)


def refresh_matches(cv: CVProfile) -> int:
    """Full refresh: dedup, link companies, enrich, then score against the CV.

    Runs the whole annotation chain so the UI can filter on salary, visa
    sponsorship, company signals, and ghost-job risk.
    """
    init_persistence()
    embedder = get_embedder()
    with get_session() as session:
        DedupService(session).run()
        link_companies(session)
        SalaryEnricher().enrich(session)
        GhostAnnotator().annotate(session)
        # Dataset-backed enrichment; skip quietly if a dataset is unavailable.
        try:
            VisaSponsorFilter.from_csv().annotate(session)
            CompanyEnricher.from_csv().annotate(session)
        except (OSError, ValueError):
            pass
        return ScoringService(session, embedder=embedder).score_all(cv)


def search_jobs(
    limit: int = 25,
    min_score: float = 0.0,
    remote_only: bool = False,
    max_ghost_score: float | None = None,
    new_grad_only: bool = False,
    internships_only: bool = False,
    sponsors_visa_only: bool = False,
    cv: CVProfile | None = None,
    query: str = "",
    location: str = "",
    source: str = "",
) -> dict[str, Any]:
    """Non-duplicate jobs, best match first, filtered before ``limit`` applies.

    Pass the active ``cv``: stored scores are shared by every session, so only
    those computed from this CV and the current posting are shown, filtered or
    ranked. Any other score is withheld and flagged ``score_stale``.

    ``query`` (title, company, description) and ``location`` are plain text
    searches in which every word must occur; a remote job also answers
    "remote". ``source`` is one of the returned ``sources``. Returns:

    - ``jobs``: at most ``limit`` cards
    - ``total``: how many jobs pass the filters, shown or not
    - ``available``: how many jobs there are without any filter
    - ``stale_scores``: how many pass every filter except ``min_score`` but
      hold an out-of-date score, which a minimum therefore hides
    - ``sources``: every source among the available jobs
    """
    with get_session() as session:
        rows = JobRepository(session).list(include_duplicates=False)

        # Blacklisting a company must remove it from discovery, not just block
        # the application at save time -- otherwise the same rejected employer
        # keeps filling the results. Matched on normalized_name so "Acme Inc"
        # and "Acme" collapse, and on the job's own company_name so this holds
        # even for rows link_companies() has not linked yet.
        blacklisted = {
            c.normalized_name
            for c in session.exec(select(Company).where(Company.blacklisted)).all()
        }
        if blacklisted:
            rows = [
                r
                for r in rows
                if normalize_company_name(r.company_name or "") not in blacklisted
            ]
        available = len(rows)
        sources = sorted({r.source for r in rows})

        if source:
            rows = [r for r in rows if r.source == source]
        if location.strip():
            rows = [
                r
                for r in rows
                if matches_words(location, r.location, "remote" if r.remote else None)
            ]
        if query.strip():
            rows = [
                r
                for r in rows
                if matches_words(query, r.title, r.company_name, r.description)
            ]
        if remote_only:
            rows = filter_remote(rows)
        if max_ghost_score is not None:
            rows = exclude_ghosts(rows, max_ghost_score=max_ghost_score)
        if new_grad_only:
            rows = [r for r in rows if is_new_grad(r.title, r.description or "")]
        if internships_only:
            rows = [r for r in rows if is_internship(r.title, r.description or "")]

        # Company-derived signals need the linked Company row.
        companies = {}
        for row in rows:
            if row.company_id and row.company_id not in companies:
                companies[row.company_id] = session.get(Company, row.company_id)
        if sponsors_visa_only:
            rows = [
                r
                for r in rows
                if r.company_id
                and getattr(companies.get(r.company_id), "sponsors_visa", False)
            ]

        stale = stale_scores(rows, cv_fingerprint(cv) if cv else None)
        if min_score:
            rows = filter_by_min_score(
                [r for r in rows if r.id not in stale], min_score
            )

        return {
            "jobs": [
                _job_to_dict(
                    r,
                    companies.get(r.company_id) if r.company_id else None,
                    stale.get(r.id),
                )
                for r in rank_jobs(rows, stale)[:limit]
            ],
            "total": len(rows),
            "available": available,
            "stale_scores": len(stale),
            "sources": sources,
        }


def top_jobs(limit: int = 25, **filters: Any) -> list[dict[str, Any]]:
    """Just the cards of :func:`search_jobs`, which documents the filters."""
    return search_jobs(limit=limit, **filters)["jobs"]


def _job_to_dict(row, company=None, stale_reason: str | None = None) -> dict[str, Any]:
    """A job card. A stale score is withheld, so no caller can show it as current."""
    explanation = {} if stale_reason else row.match_explanation or {}
    return {
        "id": row.id,
        "title": row.title,
        "company": row.company_name,
        "location": row.location,
        "url": row.url,
        "source": row.source,
        "source_id": row.source_id,
        "attribution": attribution_notice(row.source),
        "remote": row.remote,
        "score": None if stale_reason else row.match_score,
        "score_stale": stale_reason is not None,
        "score_stale_reason": stale_reason,
        "matched": explanation.get("matched_keywords", []),
        "missing": explanation.get("missing_keywords", []),
        "match_note": explanation.get("note"),
        "salary_min": row.salary_min,
        "salary_max": row.salary_max,
        "salary_currency": row.salary_currency,
        "date_posted": row.date_posted.isoformat() if row.date_posted else None,
        "ghost_score": row.ghost_score,
        "dedup_key": row.dedup_key,
        "sponsors_visa": getattr(company, "sponsors_visa", None),
        "glassdoor_rating": getattr(company, "glassdoor_rating", None),
        "had_layoffs": getattr(company, "had_layoffs", None),
    }


# --------------------------------------------------------------------------- #
# Pipeline / tracking
# --------------------------------------------------------------------------- #


def add_to_pipeline(job_id: int, cv_profile_id: int | None = None) -> dict[str, Any]:
    """Create a SAVED application for a job. Returns a status dict."""
    init_persistence()
    with get_session() as session:
        job = JobRepository(session).get(job_id)
        if job is None:
            return {"ok": False, "error": "This posting is no longer available."}
        try:
            app = TrackingService(session).create_application(job, cv_profile_id)
            return {"ok": True, "application_id": app.id, "status": app.status.value}
        except DuplicateApplicationError as exc:
            return {
                "ok": False,
                "error": f"duplicate: {exc}",
                "application_id": exc.application_id,
                "status": exc.status.value,
            }
        except BlacklistedCompanyError as exc:
            return {"ok": False, "error": f"blacklisted: {exc}"}


#: ``error`` strings from tracking writes are shown to people as they are.
_APPLICATION_GONE = "This application is no longer in your pipeline."


def advance_application(application_id: int, new_status: str) -> dict[str, Any]:
    """Move an application to another stage, or say which stage it is really at.

    A database failure raises after its transaction is rolled back; the
    stored status is unchanged either way.
    """
    from .db.tables import ApplicationRow

    try:
        target = ApplicationStatus(new_status)
    except ValueError:
        return {"ok": False, "error": "Choose one of the listed stages."}
    with get_session() as session:
        app = session.get(ApplicationRow, application_id)
        if app is None:
            return {"ok": False, "error": _APPLICATION_GONE}
        try:
            TrackingService(session).transition(app, target)
        except InvalidTransition:
            return {
                "ok": False,
                "error": (
                    f"It is at {app.status.value.title()}, which cannot move to "
                    f"{target.value.title()}."
                ),
            }
        return {"ok": True, "status": target.value}


def _application_card(app, job, as_of: datetime) -> dict[str, Any]:
    """One application rendered for the UI.

    Carries the posting ``url`` so the dashboard can hand the candidate
    straight to the form the autofill extension acts on -- without it the
    board is a read-only list and the apply loop dead-ends here.
    """
    # Rows reloaded from the DB are aware already; an in-memory row or a
    # caller's naive ``as_of`` is coerced so the arithmetic can't mix the two.
    as_of = ensure_utc(as_of)
    due = (
        ensure_utc(app.next_follow_up_at)
        if app.next_follow_up_at and follow_up_applies(app.status)
        else None
    )
    applied = ensure_utc(app.applied_at) if app.applied_at else None
    return {
        "application_id": app.id,
        "job_id": job.id if job else None,
        "title": job.title if job else "(job removed)",
        "company": job.company_name if job else "",
        "url": job.url if job else None,
        "status": app.status.value,
        "notes": app.notes or "",
        "applied_at": applied.isoformat() if applied else None,
        "days_since_applied": (as_of - applied).days if applied else None,
        "next_follow_up": due.isoformat() if due else None,
        "days_until_follow_up": (due.date() - as_of.date()).days if due else None,
        "overdue": bool(due and due <= as_of),
    }


def pipeline_board() -> dict[str, list[dict[str, Any]]]:
    """Kanban board: status -> list of application cards."""
    with get_session() as session:
        board = TrackingService(session).board()
        jobs = JobRepository(session)
        as_of = utc_now()
        out: dict[str, list[dict[str, Any]]] = {}
        for status, apps in board.items():
            out[status] = [
                _application_card(
                    app, jobs.get(app.job_id) if app.job_id else None, as_of
                )
                for app in apps
            ]
        return out


def due_followups() -> list[dict[str, Any]]:
    """Applications whose follow-up date has arrived, most overdue first.

    The reminder surface the candidate acts on: every still-active
    application they said they would chase and haven't.
    """
    init_persistence()
    with get_session() as session:
        as_of = utc_now()
        jobs = JobRepository(session)
        cards = [
            _application_card(app, jobs.get(app.job_id) if app.job_id else None, as_of)
            for app in TrackingService(session).due_followups(as_of=as_of)
        ]
        cards.sort(key=lambda c: c["next_follow_up"] or "")
        return cards


def snooze_followup(application_id: int, days: int) -> dict[str, Any]:
    """Push an application's follow-up ``days`` out, never into the past.

    ``next_follow_up`` is ``None`` when the stage takes no reminder.
    """
    from .db.tables import ApplicationRow

    with get_session() as session:
        app = session.get(ApplicationRow, application_id)
        if app is None:
            return {"ok": False, "error": _APPLICATION_GONE}
        try:
            TrackingService(session).snooze_followup(app, days)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "next_follow_up": app.next_follow_up_at.isoformat()
            if app.next_follow_up_at
            else None,
        }


def set_application_notes(application_id: int, notes: str) -> dict[str, Any]:
    """Save the candidate's own notes against an application."""
    from .db.tables import ApplicationRow

    with get_session() as session:
        app = session.get(ApplicationRow, application_id)
        if app is None:
            return {"ok": False, "error": _APPLICATION_GONE}
        app.notes = notes
        app.updated_at = utc_now()
        session.add(app)
        return {"ok": True}


def export_all_data(storage: LocalStorage) -> str:
    """Build the "Export All Data (ZIP)" bundle and return its path.

    The user's own data on their own machine, readable: local artifacts
    (drafts, job-posting backups, markdown exports) plus what lives in the
    encrypted DB -- every pipeline application with its notes, and each
    saved CV/candidate profile, contacts, jobs, drafts and suppression records
    -- decrypted into JSON. Mirrors the existing
    readable-export design of :meth:`LocalStorage.create_export_zip`.
    """
    from .db.tables import (
        ApplicationRow,
        ContactRow,
        EmailDraftRow,
        JobPostingRow,
        SuppressionRow,
    )

    init_persistence()
    extra: dict[str, Any] = {}
    with get_session() as session:
        for filename, model in (
            ("companies", Company),
            ("jobs", JobPostingRow),
            ("contacts", ContactRow),
            ("gmail_drafts", EmailDraftRow),
            ("suppression", SuppressionRow),
        ):
            extra[f"database/{filename}.json"] = [
                row.model_dump(mode="json") for row in session.exec(select(model))
            ]
        jobs = JobRepository(session)
        applications = []
        for app in session.exec(
            select(ApplicationRow).order_by(col(ApplicationRow.id))
        ):
            job = jobs.get(app.job_id) if app.job_id else None
            due = app.next_follow_up_at if follow_up_applies(app.status) else None
            applications.append(
                {
                    "application_id": app.id,
                    # Same id as cv_profiles/saved_cv_<id>.json; null if none.
                    "cv_profile_id": app.cv_profile_id,
                    "title": job.title if job else None,
                    "company": job.company_name if job else None,
                    "location": job.location if job else None,
                    "url": job.url if job else None,
                    "status": app.status.value,
                    "notes": app.notes or "",
                    "applied_at": _iso(app.applied_at),
                    "next_follow_up": _iso(due),
                    "created_at": _iso(app.created_at),
                    "updated_at": _iso(app.updated_at),
                }
            )
        extra["pipeline/applications.json"] = applications

        cv_ids = session.exec(
            select(CVProfileRow.id)
            .where(col(CVProfileRow.payload).is_not(None))
            .order_by(col(CVProfileRow.id))
        ).all()
        cvs = CVRepository(session)
        for cv_id in cv_ids:
            if cv_id is None:
                continue
            profile = cvs.get(cv_id)
            if profile is not None:
                extra[f"cv_profiles/saved_cv_{cv_id}.json"] = profile.model_dump(
                    mode="json"
                )
            candidate = cvs.get_candidate(cv_id)
            if candidate is not None:
                extra[f"candidate_profiles/saved_candidate_{cv_id}.json"] = (
                    candidate.model_dump(mode="json")
                )
    return storage.create_export_zip(extra=extra)


def _iso(value: datetime | None) -> str | None:
    return ensure_utc(value).isoformat() if value else None


def funnel() -> dict[str, Any]:
    """Stage counts plus the stage-to-stage conversion rates.

    Raw counts alone don't tell a candidate whether the problem is the resume
    (few applications convert to screens) or the interview (screens don't
    convert to offers), which is the whole point of looking at a funnel.
    """
    with get_session() as session:
        f = compute_funnel(ApplicationRepository(session).list())
        ladder = [
            ApplicationStatus.APPLIED,
            ApplicationStatus.SCREENING,
            ApplicationStatus.INTERVIEW,
            ApplicationStatus.OFFER,
        ]
        return {
            "total": f.total,
            "counts": f.counts,
            "reached": f.reached,
            "rejected": f.rejected,
            "withdrawn": f.withdrawn,
            "conversion": {
                f"{a.value}_to_{b.value}": f.conversion(a, b)
                for a, b in pairwise(ladder)
            },
        }


def _digest(cv: CVProfile | None, limit: int) -> Digest:
    with get_session() as session:
        rows = JobRepository(session).list(include_duplicates=False)
        stale = stale_scores(rows, cv_fingerprint(cv) if cv else None)
        return build_digest(rows, limit=limit, stale=stale)


def digest_markdown(limit: int = 10, cv: CVProfile | None = None) -> str:
    """Top jobs as Markdown; only scores current for ``cv`` are quoted."""
    return _digest(cv, limit).to_markdown()


def digest_rss(limit: int = 10, cv: CVProfile | None = None) -> str:
    """The same digest as an RSS feed (for feed readers / static hosting)."""
    return _digest(cv, limit).to_rss()


def interview_questions(job: JobPosting, limit: int = 10) -> list[str]:
    """Likely interview questions derived from the job description."""
    return generate_interview_questions(job, limit=limit)


def interview_prep_note(job: JobPosting) -> str | None:
    """A caveat to show beside questions that are not specific to this job."""
    return _interview_prep_note(job)


# --------------------------------------------------------------------------- #
# Capability / data-availability reporting
# --------------------------------------------------------------------------- #


def data_status() -> dict[str, Any]:
    """Report which real datasets and models are actually available.

    The UI uses this to disable filters it cannot answer honestly and to say
    whether matching is semantic or a lexical fallback -- rather than quietly
    presenting degraded results as if they were the real thing.
    """
    visa = VisaSponsorFilter.from_csv()
    company = CompanyEnricher.from_csv()
    embedder = get_embedder()
    semantic = type(embedder).__name__ == "SentenceTransformerEmbedder"
    return {
        "visa_dataset_loaded": visa.loaded,
        "visa_employer_count": len(visa),
        "visa_dataset_path": visa.source,
        "company_dataset_loaded": company.loaded,
        "company_dataset_path": company.source,
        "embedder": type(embedder).__name__,
        "semantic_embeddings": semantic,
    }


# --------------------------------------------------------------------------- #
# Outreach compliance gate (no DB write; suppression check reads DB)
# --------------------------------------------------------------------------- #


def compliance_gate(
    draft,
    config: ComplianceConfig,
    lia: LIARecord,
    resolver=None,
) -> SendDecision:
    """Run the pre-send gate. Returns a decision (never sends)."""
    init_persistence()
    with get_session() as session:
        service = OutreachService(session, config, resolver=resolver)
        return service.prepare_send(draft, lia)


def create_gmail_draft(
    draft: EmailDraft,
    config: ComplianceConfig,
    lia: LIARecord,
    gmail_client=None,
    resolver=None,
) -> EmailDraft:
    """Recheck current content/recipient and export only the compliant body.

    A preview decision is not authorization for a later, possibly edited
    draft. Keeping the gate and Gmail call together also survives UI reruns.
    This creates a draft for human review; it never sends email.
    """
    decision = compliance_gate(draft, config, lia, resolver=resolver)
    if not decision.allowed:
        raise ValueError(f"Outreach blocked: {decision.reason}")
    if gmail_client is None:
        from .gmail_drafts import GmailDraftClient

        gmail_client = GmailDraftClient()
        if not gmail_client.authenticate():
            raise ValueError("Gmail authentication was not completed.")
    with get_session() as session:
        # Serialize the final quota check and successful export record. SQLite
        # needs its write lock before reading; Postgres uses a transaction-scoped
        # advisory lock. OAuth runs above so it never holds this lock open.
        dialect = session.get_bind().dialect.name
        if dialect == "sqlite":
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        elif dialect == "postgresql":
            session.execute(text("SELECT pg_advisory_xact_lock(4846243046034915655)"))
        else:
            raise ValueError("Outreach quota locking requires SQLite or Postgres.")
        decision = OutreachService(session, config, resolver=resolver).prepare_send(
            draft, lia
        )
        if not decision.allowed:
            raise ValueError(f"Outreach blocked: {decision.reason}")
        prepared = EmailDraft.model_validate(
            {**draft.model_dump(), "body": decision.body}
        )
        prepared.gmail_draft_id = gmail_client.create_draft(
            to=prepared.recipient_email,
            subject=prepared.subject,
            body=prepared.body,
        )
        DraftRepository(session).save(prepared)
    return prepared


def record_opt_out(email: str) -> None:
    """Block all later outreach to an address. Raises ``ValueError`` for a typo.

    Only a keyed hash is stored, so a mistyped address could never be noticed.
    """
    email = email.strip()
    if not verify_email(email, resolver=lambda _: None, require_mx=False).syntax_ok:
        raise ValueError("Enter a valid email address, such as name@company.com.")
    with get_session() as session:
        OutreachService(
            session,
            ComplianceConfig("x", "x@x.com", "addr", "mailto:x@x.com"),
        ).opt_out(email)


# --------------------------------------------------------------------------- #
# Careers-URL discovery (ATS detection -> JSON-LD fallback)
# --------------------------------------------------------------------------- #


def discover_from_url(url: str, client=None, fetcher=None) -> dict[str, Any]:
    """Discover jobs from a company careers URL, API-first.

    1. Detect the ATS from the URL. If recognized, pull the structured feed via
       its public API (best data, zero scraping).
    2. Otherwise fetch the page politely (robots.txt honored, rate-limited) and
       extract any ``schema.org/JobPosting`` JSON-LD.

    Returns a summary dict; ingested jobs are persisted.
    """
    init_persistence()
    match = detect(url=url)
    if match is not None and match.ats_type in _ATS_SOURCES:
        result = ingest_ats(match.ats_type, match.slug, client=client)
        return {
            "method": "ats",
            "ats_type": match.ats_type,
            "slug": match.slug,
            "fetched": result.fetched,
            "stored": result.upserted,
            "errors": result.errors,
            "warnings": result.warnings,
        }

    if match is not None:
        # Recognized but unsupported (e.g. Workday) -- say so rather than
        # silently scraping.
        return {
            "method": "unsupported_ats",
            "ats_type": match.ats_type,
            "slug": match.slug,
            "fetched": 0,
            "stored": 0,
            "errors": [
                f"{match.ats_type} has no public feed adapter; "
                "paste the job description instead."
            ],
        }

    # JSON-LD fallback.
    fetcher = fetcher or PoliteFetcher(client=client)
    try:
        response = fetcher.get(url)
    except RobotsDisallowed:
        return {
            "method": "jsonld",
            "fetched": 0,
            "stored": 0,
            "errors": ["robots.txt disallows fetching this URL"],
        }
    except Exception as exc:
        return {"method": "jsonld", "fetched": 0, "stored": 0, "errors": [str(exc)]}

    found = extract_jsonld_jobs(response.text, page_url=url)
    if not found:
        return {
            "method": "jsonld",
            "fetched": 0,
            "stored": 0,
            "errors": ["no JSON-LD JobPosting found on the page"],
        }

    stored = 0
    with get_session() as session:
        repo = JobRepository(session)
        for fj in found:
            row = repo.upsert(fj.job, source=fj.source, source_id=fj.source_id)
            row.remote = fj.remote
            row.salary_min = fj.salary_min
            row.salary_max = fj.salary_max
            row.salary_currency = fj.salary_currency
            row.employment_type = fj.employment_type
            # Same aware-UTC coercion as IngestionService.ingest -- JSON-LD
            # `datePosted` may be naive or carry any offset.
            row.date_posted = ensure_utc(fj.date_posted) if fj.date_posted else None
            session.add(row)
            stored += 1
    return {
        "method": "jsonld",
        "fetched": len(found),
        "stored": stored,
        "errors": [],
    }


# --------------------------------------------------------------------------- #
# Resume tooling (no DB required -- pure functions over a CVProfile)
# --------------------------------------------------------------------------- #


def build_cv_profile(data: dict[str, Any]) -> CVProfile:
    """Create a validated CV only from explicit user-supplied facts."""
    return _build_cv_profile(data)


def assess_resume(cv: CVProfile, job: JobPosting | None = None) -> dict[str, Any]:
    """Explain local CV completeness and optional job evidence coverage."""
    return _assess_resume(cv, job)


def lint_resume(cv: CVProfile, raw_text: str | None = None) -> dict[str, Any]:
    """ATS-friendliness report: issues grouped by severity + a pass/fail flag."""
    issues = ats_lint(cv, raw_text)
    return {
        "ok": not any(i.severity == "error" for i in issues),
        "errors": [i.message for i in issues if i.severity == "error"],
        "warnings": [i.message for i in issues if i.severity == "warning"],
        "info": [i.message for i in issues if i.severity == "info"],
    }


def extension_profile(
    cv: CVProfile,
    candidate: CandidateProfile | None = None,
    include_resume: bool = False,
) -> dict[str, Any]:
    """The autofill extension's import JSON, built from the parsed CV.

    The seven identity keys match ``extension/src/field_mapping.js`` and are
    always strings (empty when unknown, so the extension skips the input).
    With a ``candidate`` profile, ``location`` comes from it, the first
    website backs an empty ``portfolio``, and an ``answers`` object carries
    the screening answers the candidate actually gave (see
    :func:`core.apply.build_answers`; absent key = unknown = left blank and
    flagged by the extension). With ``include_resume`` a ``resume`` block
    embeds the ATS-clean PDF for the extension to attach to the resume input.

    The app generates readable JSON for the candidate to import into the
    popup; this handoff needs no app API server or app-origin permission.
    The extension has separate permissions for supported employer forms,
    which the human reviews and submits. ``extension/src/popup.js``
    ``parseImport`` whitelists every key and type on the way in.
    """
    profile: dict[str, Any] = {
        "fullName": cv.name or "",
        "email": cv.email or "",
        "phone": cv.phone or "",
        "linkedin": cv.linkedin or "",
        "github": cv.github or "",
        "portfolio": cv.portfolio or "",
        "location": "",
    }
    if candidate is not None:
        profile["location"] = candidate.location or ""
        if not profile["portfolio"] and candidate.websites:
            profile["portfolio"] = candidate.websites[0]
        answers = build_answers(candidate)
        if answers:
            profile["answers"] = answers
    if include_resume:
        profile["resume"] = resume_attachment(resume_pdf(cv), cv.name)
    return profile


# --------------------------------------------------------------------------- #
# Apply flow (stored job -> its real application form)
# --------------------------------------------------------------------------- #


def apply_target(job_id: int) -> dict[str, Any]:
    """Where to apply for a stored job, and whether autofill covers that page.

    ``{"ok", "job_id", "title", "company", "url", "ats",
    "autofill_supported", "note"}``. ``url`` is ``None`` unless it is a real
    http(s) link; ``autofill_supported`` is true only on hosts the extension's
    manifest injects into.
    """
    init_persistence()
    with get_session() as session:
        row = JobRepository(session).get(job_id)
        if row is None:
            return {"ok": False, "job_id": job_id, "error": "job not found"}
        return {
            "ok": True,
            "job_id": job_id,
            "title": row.title,
            "company": row.company_name,
            **resolve_apply_url(row.url).to_dict(),
        }


def mark_applied(job_id: int, cv_profile_id: int | None = None) -> dict[str, Any]:
    """Record that the human submitted an application for a job.

    Tracks the job if it isn't yet, then moves SAVED -> APPLIED (which starts
    the follow-up reminder). A further-along status is left alone
    (``changed: False``); a closed (rejected/withdrawn) one is reported.
    """
    from .db.tables import ApplicationRow

    init_persistence()
    with get_session() as session:
        job = JobRepository(session).get(job_id)
        if job is None:
            return {"ok": False, "error": "job not found"}
        tracker = TrackingService(session)
        app = tracker.apps.get_by_dedup(job.dedup_key, cv_profile_id)
        if app is None:
            try:
                app = tracker.create_application(job, cv_profile_id)
            except BlacklistedCompanyError as exc:
                return {"ok": False, "error": f"blacklisted: {exc}"}
            except DuplicateApplicationError as exc:  # added by another session
                app = session.get(ApplicationRow, exc.application_id)
                assert app is not None
        if app.status in (ApplicationStatus.REJECTED, ApplicationStatus.WITHDRAWN):
            return {
                "ok": False,
                "application_id": app.id,
                "status": app.status.value,
                "error": f"application is already {app.status.value}",
            }
        changed = app.status == ApplicationStatus.SAVED
        if changed:
            tracker.transition(app, ApplicationStatus.APPLIED)
        return {
            "ok": True,
            "application_id": app.id,
            "status": app.status.value,
            "changed": changed,
        }


def resume_pdf(cv: CVProfile) -> bytes:
    """Render an ATS-clean, single-column, selectable-text PDF."""
    return render_pdf(to_json_resume(cv))


def resume_markdown(cv: CVProfile) -> str:
    return render_markdown(to_json_resume(cv))


def resume_latex(cv: CVProfile) -> str:
    """Generate escaped XeLaTeX source; fonts come with the project ZIP."""
    return render_latex(to_json_resume(cv))


def resume_latex_project(cv: CVProfile) -> bytes:
    """Downloadable project ZIP; no upload, compiler or persistence involved."""
    return render_latex_project(to_json_resume(cv))


def resume_json(cv: CVProfile) -> dict[str, Any]:
    """The JSON Resume document (portable interchange format)."""
    return to_json_resume(cv)


def tailor_for_job(cv: CVProfile, job: JobPosting) -> dict[str, Any]:
    """Truthfully tailor a CV to a job.

    Returns the tailored profile plus the report. Never fabricates -- the
    underlying service raises if the tailored copy would add skills or
    experience the candidate doesn't have.
    """
    tailored, report = tailor_resume(cv, job, embedder=get_embedder())
    return {
        "profile": tailored,
        "emphasized": report.emphasized_skills,
        "gaps": report.gaps,
        "reordered_experience": report.reordered_experience,
    }


def cover_letter_for_job(
    llm, cv: CVProfile, job: JobPosting, tone: str = "professional"
) -> dict[str, Any]:
    """Draft a cover letter grounded in the CV.

    Same contract as :func:`tailor_for_job`: the underlying service raises
    rather than ship a letter that invents an employer or a metric.
    """
    letter, report = _generate_cover_letter(llm, cv, job, tone=tone)
    return {
        "letter": letter,
        "gaps": report.gaps,
        "cited_metrics": report.cited_metrics,
        "word_count": report.word_count,
    }
