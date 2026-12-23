"""
Repositories: the only place domain models meet the database.

Each repository converts between ``core.models`` domain objects and the
SQLModel rows in ``core.db.tables``, and encapsulates the queries the rest of
the app needs. Upserts key off natural identifiers (``(source, source_id)`` for
jobs, or the posting's own content when a source gives no id; ``email_hash`` for
suppression) so re-ingesting is idempotent.
"""

from __future__ import annotations

import json
from typing import Optional

from sqlmodel import Session, col, select

from ..candidate import CandidateProfile
from ..models import CVProfile, EmailDraft, JobPosting
from ..normalize import compute_dedup_key, normalize_company_name, utc_now
from .crypto import decrypt_payload, deterministic_hash
from .tables import (
    ApplicationRow,
    ApplicationStatus,
    Company,
    ContactRow,
    CVProfileRow,
    EmailDraftRow,
    JobPostingRow,
    SuppressionRow,
)

# --------------------------------------------------------------------------- #
# Converters
# --------------------------------------------------------------------------- #


def job_to_row(
    job: JobPosting, source: str, source_id: str | None = None
) -> JobPostingRow:
    """Convert a domain :class:`JobPosting` into a persistable row."""
    return JobPostingRow(
        source=source,
        source_id=source_id,
        title=job.title,
        company_name=job.company,
        location=job.location,
        url=job.url,
        description=job.description,
        salary_currency=None,
        dedup_key=compute_dedup_key(job.title, job.company, job.location),
        extra={
            "requirements": job.requirements,
            "nice_to_have": job.nice_to_have,
            "tech_stack": job.tech_stack,
            "problems": job.problems,
            "benefits": job.benefits,
            "salary_range": job.salary_range,
            "relevance_score": job.relevance_score,
        },
    )


def row_to_job(row: JobPostingRow) -> JobPosting:
    extra = row.extra or {}
    return JobPosting(
        title=row.title,
        company=row.company_name,
        location=row.location,
        url=row.url,
        description=row.description,
        requirements=extra.get("requirements", []),
        nice_to_have=extra.get("nice_to_have", []),
        tech_stack=extra.get("tech_stack", []),
        problems=extra.get("problems", []),
        benefits=extra.get("benefits", []),
        salary_range=extra.get("salary_range"),
        relevance_score=extra.get("relevance_score", 0.0),
    )


# --------------------------------------------------------------------------- #
# Company
# --------------------------------------------------------------------------- #


class CompanyRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_or_create(self, name: str, **kwargs) -> Company:
        normalized = normalize_company_name(name)
        existing = self.session.exec(
            select(Company).where(Company.normalized_name == normalized)
        ).first()
        if existing:
            for key, value in kwargs.items():
                if value is not None:
                    setattr(existing, key, value)
            self.session.add(existing)
            return existing
        company = Company(name=name, normalized_name=normalized, **kwargs)
        self.session.add(company)
        self.session.flush()
        return company


# --------------------------------------------------------------------------- #
# Jobs
# --------------------------------------------------------------------------- #


def _same_text(a: str | None, b: str | None) -> bool:
    """Equal apart from letter case and spacing."""
    return (a or "").casefold().split() == (b or "").casefold().split()


class JobRepository:
    def __init__(self, session: Session):
        self.session = session

    def upsert(
        self, job: JobPosting, source: str, source_id: str | None = None
    ) -> JobPostingRow:
        """Insert or update a job keyed on (source, source_id).

        Falls back to the posting's own content when the source provides no id;
        see :meth:`_find_without_id`.
        """
        # Adapters stringify the provider's id, so a missing one arrives as
        # "None". As an id it would make every such posting overwrite the last.
        if source_id in ("", "None"):
            source_id = None
        row = job_to_row(job, source, source_id)
        existing: Optional[JobPostingRow]
        if source_id is None:
            existing = self._find_without_id(row)
        else:
            existing = self.session.exec(
                select(JobPostingRow).where(
                    JobPostingRow.source == source,
                    JobPostingRow.source_id == source_id,
                )
            ).first()
        if existing is None:
            self.session.add(row)
            self.session.flush()
            return row
        # What the source left out this time is not evidence that it is gone.
        if not row.description.strip():
            row.description = existing.description
        if source_id is None and not row.url:
            row.url = existing.url
        # Another employer's enrichment (visa, layoffs) must not carry over;
        # facade.link_companies sets the new link.
        if normalize_company_name(existing.company_name) != normalize_company_name(
            row.company_name
        ):
            existing.company_id = None
        # Update mutable fields in place.
        for field in (
            "title",
            "company_name",
            "location",
            "url",
            "description",
            "extra",
        ):
            setattr(existing, field, getattr(row, field))
        existing.dedup_key = row.dedup_key
        existing.fetched_at = utc_now()
        self.session.add(existing)
        self.session.flush()
        return existing

    def _find_without_id(self, row: JobPostingRow) -> Optional[JobPostingRow]:
        """The stored posting that ``row``, which has no source id, repeats.

        A match is overwritten, so this is stricter than the dedup key alone:
        title and location must read the same (the key drops the difference
        between "C++" and "C#", or a second city word), and two known URLs must
        be equal. A posting without a URL matches one that has it, unless there
        are several to choose from.

        Imports used to add a copy each time. Those copies stay, because an
        application may refer to any of them; the oldest, which deduplication
        keeps visible, is the one that gets updated.
        """
        candidates = [
            stored
            for stored in self.session.exec(
                select(JobPostingRow)
                .where(
                    JobPostingRow.source == row.source,
                    col(JobPostingRow.source_id).is_(None),
                    JobPostingRow.dedup_key == row.dedup_key,
                )
                .order_by(col(JobPostingRow.id))
            )
            if _same_text(stored.title, row.title)
            and _same_text(stored.location, row.location)
        ]
        for stored in candidates:
            if (stored.url or None) == (row.url or None):
                return stored
        one_sided = [c for c in candidates if not (c.url and row.url)]
        return one_sided[0] if len({c.url for c in one_sided}) == 1 else None

    def get(self, job_id: int) -> Optional[JobPostingRow]:
        return self.session.get(JobPostingRow, job_id)

    def list(self, include_duplicates: bool = False) -> list[JobPostingRow]:
        stmt = select(JobPostingRow)
        if not include_duplicates:
            stmt = stmt.where(JobPostingRow.is_duplicate == False)  # noqa: E712
        return list(self.session.exec(stmt).all())

    def count(self) -> int:
        return len(list(self.session.exec(select(JobPostingRow)).all()))


# --------------------------------------------------------------------------- #
# CV profiles
# --------------------------------------------------------------------------- #


class CVRepository:
    def __init__(self, session: Session):
        self.session = session

    def save(self, profile: CVProfile) -> CVProfileRow:
        row = CVProfileRow(
            name=profile.name,
            email=profile.email,
            phone=profile.phone,
            linkedin=profile.linkedin,
            github=profile.github,
            summary=profile.summary,
            payload=profile.model_dump_json(),
        )
        self.session.add(row)
        self.session.flush()
        return row

    def get(self, cv_id: int) -> Optional[CVProfile]:
        row = self.session.get(CVProfileRow, cv_id)
        if row is None or not row.payload:
            return None
        return CVProfile.model_validate_json(row.payload)

    # -- Application answers stored beside the CV ------------------------- #

    def get_candidate(self, cv_id: int) -> Optional[CandidateProfile]:
        """The answers saved for a CV; empty (all unknown) if none yet.

        ``None`` only when the CV row itself doesn't exist.
        """
        row = self.session.get(CVProfileRow, cv_id)
        if row is None:
            return None
        if not row.candidate_payload:
            return CandidateProfile()
        return CandidateProfile.model_validate_json(row.candidate_payload)

    def save_candidate(self, cv_id: int, candidate: CandidateProfile) -> bool:
        """Replace the answers saved for a CV. False if the CV doesn't exist."""
        row = self.session.get(CVProfileRow, cv_id)
        if row is None:
            return False
        row.candidate_payload = candidate.model_dump_json()
        self.session.add(row)
        self.session.flush()
        return True


# --------------------------------------------------------------------------- #
# Contacts
# --------------------------------------------------------------------------- #


class ContactRepository:
    def __init__(self, session: Session):
        self.session = session

    def save(self, name: str, email: str | None = None, **kwargs) -> ContactRow:
        row = ContactRow(
            name=name,
            email=email,
            email_hash=deterministic_hash(email) if email else None,
            **kwargs,
        )
        self.session.add(row)
        self.session.flush()
        return row


# --------------------------------------------------------------------------- #
# Email drafts
# --------------------------------------------------------------------------- #


class DraftRepository:
    def __init__(self, session: Session):
        self.session = session

    def save(self, draft: EmailDraft, job_id: int | None = None) -> EmailDraftRow:
        row = EmailDraftRow(
            subject=draft.subject,
            body=draft.body,
            recipient_email=draft.recipient_email,
            recipient_name=draft.recipient_name,
            job_id=job_id,
            company=draft.company,
            job_title=draft.job_title,
            word_count=draft.word_count,
            gmail_draft_id=draft.gmail_draft_id,
        )
        self.session.add(row)
        self.session.flush()
        return row


# --------------------------------------------------------------------------- #
# Applications
# --------------------------------------------------------------------------- #


class ApplicationRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_by_dedup(
        self, dedup_key: str, cv_profile_id: int | None
    ) -> Optional[ApplicationRow]:
        return self.session.exec(
            # Legacy rows with a NULL CV can share a key. Prefer a live
            # application, then the newest record within each group.
            select(ApplicationRow)
            .where(
                ApplicationRow.job_dedup_key == dedup_key,
                ApplicationRow.cv_profile_id == cv_profile_id,
            )
            .order_by(
                col(ApplicationRow.status).in_(
                    [ApplicationStatus.REJECTED, ApplicationStatus.WITHDRAWN]
                ),
                col(ApplicationRow.id).desc(),
            )
            .limit(1)
        ).first()

    def create(
        self,
        job: JobPostingRow,
        cv_profile_id: int | None = None,
        status: ApplicationStatus = ApplicationStatus.SAVED,
    ) -> ApplicationRow:
        row = ApplicationRow(
            job_id=job.id,
            job_dedup_key=job.dedup_key,
            cv_profile_id=cv_profile_id,
            status=status,
        )
        self.session.add(row)
        self.session.flush()
        return row

    def list(self) -> list[ApplicationRow]:
        return list(self.session.exec(select(ApplicationRow)).all())


# --------------------------------------------------------------------------- #
# Suppression list
# --------------------------------------------------------------------------- #


class SuppressionRepository:
    def __init__(self, session: Session):
        self.session = session

    def add(self, email: str, reason: str = "opt_out") -> SuppressionRow:
        h = deterministic_hash(email)
        existing = self.session.exec(
            select(SuppressionRow).where(SuppressionRow.email_hash == h)
        ).first()
        if existing:
            return existing
        row = SuppressionRow(email_hash=h, reason=reason)
        self.session.add(row)
        self.session.flush()
        return row

    def is_suppressed(self, email: str) -> bool:
        h = deterministic_hash(email)
        return (
            self.session.exec(
                select(SuppressionRow).where(SuppressionRow.email_hash == h)
            ).first()
            is not None
        )


# --------------------------------------------------------------------------- #
# JSON import path (migration off the legacy careeragent_data/ files)
# --------------------------------------------------------------------------- #


def import_legacy_json(session: Session, data_dir: str) -> dict[str, int]:
    """Import legacy filesystem JSON (careeragent_data/) into the DB.

    Returns a count of imported records per type. Missing directories are
    skipped so this is safe to run on a fresh checkout.
    """
    import os

    counts = {"job_postings": 0, "cv_profiles": 0, "email_drafts": 0}
    jobs = JobRepository(session)
    cvs = CVRepository(session)
    drafts = DraftRepository(session)

    def _load_dir(subdir: str):
        path = os.path.join(data_dir, subdir)
        if not os.path.isdir(path):
            return
        for fname in sorted(os.listdir(path)):
            if not fname.endswith(".json"):
                continue
            with open(os.path.join(path, fname), encoding="utf-8") as fh:
                yield decrypt_payload(json.load(fh))

    for data in _load_dir("job_postings"):
        jobs.upsert(JobPosting.model_validate(data), source="legacy_import")
        counts["job_postings"] += 1
    for data in _load_dir("cv_profiles"):
        cvs.save(CVProfile.model_validate(data))
        counts["cv_profiles"] += 1
    for data in _load_dir("email_drafts"):
        drafts.save(EmailDraft.model_validate(data))
        counts["email_drafts"] += 1

    return counts
