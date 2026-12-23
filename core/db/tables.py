"""
SQLModel table definitions -- the persistent schema.

These are the storage layer. Domain models in ``core.models`` remain the
validation/LLM-IO layer; converters live in ``core.db.repository``. Anything
personal (resume text, emails, phones) uses :class:`EncryptedString`.

The schema is written to be Postgres-compatible (the deployment target) while
running on SQLite for local dev, CI, and tests. Vector embeddings are stored as
JSON here; pgvector is the production swap (see ADR 0003).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, Column, DateTime, TypeDecorator, UniqueConstraint
from sqlalchemy.engine import Dialect
from sqlmodel import Field, SQLModel

from ..normalize import ensure_utc, utc_now
from .crypto import EncryptedString


class UTCDateTime(TypeDecorator[datetime]):
    """``TIMESTAMP WITH TIME ZONE`` that always hands back aware UTC.

    Every ``datetime`` column uses this explicitly (via ``sa_type``) instead
    of whatever sqlmodel would infer, so behaviour is identical across
    sqlmodel releases (ADR 0008): <=0.0.44 infers a plain naive ``DateTime``,
    >=0.0.45 infers its own ``UTCDateTime`` that *raises* on naive input.

    - **Bind:** naive values are taken to hold UTC (the pre-ADR-0008
      convention, so legacy callers keep working); aware values are converted
      to UTC. SQLite stores the result without an offset; Postgres
      ``timestamptz`` stores the instant.
    - **Result:** always aware UTC. SQLite rows -- including those written
      before the migration -- come back naive and get ``tzinfo=UTC``.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        return None if value is None else ensure_utc(value)

    def process_result_value(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        return None if value is None else ensure_utc(value)


# Streamlit's hot-reload re-execs this module's class bodies on every `.py`
# save (any file -- it re-runs the whole import chain), which would
# re-register every table below on the same shared ``SQLModel.metadata`` and
# raise ``InvalidRequestError: Table '...' is already defined for this
# MetaData instance``. ``extend_existing=True`` silences that, but it merges
# into the existing Table object rather than replacing it, so auto-created
# indexes (from ``Field(index=True)``) pile up duplicates on every reload and
# eventually break ``create_all()`` against a fresh database. This module is
# the sole owner of ``SQLModel.metadata`` (nothing else in the codebase
# defines a ``table=True`` model), so it's safe to drop everything it
# previously registered before redefining -- each execution is then a clean
# rebuild instead of an accumulating merge.
SQLModel.metadata.clear()


class ApplicationStatus(StrEnum):
    """Kanban states for an application's lifecycle."""

    SAVED = "saved"
    APPLIED = "applied"
    SCREENING = "screening"
    INTERVIEW = "interview"
    OFFER = "offer"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


class Company(SQLModel, table=True):
    __tablename__ = "company"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    normalized_name: str = Field(index=True)
    ats_type: str | None = None
    careers_url: str | None = None
    glassdoor_rating: float | None = None
    # Tri-state: True / False / None. NULL means "we have no data", which is
    # distinct from "no layoffs recorded" -- never default this to False.
    had_layoffs: bool | None = None
    sponsors_visa: bool | None = None
    blacklisted: bool = False
    created_at: datetime = Field(default_factory=utc_now, sa_type=UTCDateTime)


class JobPostingRow(SQLModel, table=True):
    __tablename__ = "job_posting"
    __table_args__ = (UniqueConstraint("source", "source_id", name="uq_source_job"),)

    id: int | None = Field(default=None, primary_key=True)
    source: str = Field(index=True)
    source_id: str | None = Field(default=None, index=True)
    title: str
    company_name: str = Field(index=True)
    company_id: int | None = Field(default=None, foreign_key="company.id")
    location: str | None = None
    remote: bool = False
    url: str | None = None
    description: str = ""
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    employment_type: str | None = None
    date_posted: datetime | None = Field(default=None, sa_type=UTCDateTime)
    fetched_at: datetime = Field(default_factory=utc_now, sa_type=UTCDateTime)

    # Enrichment / matching
    dedup_key: str = Field(default="", index=True)
    is_duplicate: bool = False
    canonical_job_id: int | None = Field(default=None, foreign_key="job_posting.id")
    match_score: float | None = None
    match_explanation: dict | None = Field(default=None, sa_column=Column(JSON))
    embedding: list | None = Field(default=None, sa_column=Column(JSON))
    ghost_score: float | None = None

    # Structured extras from the source (requirements, tech_stack, ...)
    extra: dict | None = Field(default=None, sa_column=Column(JSON))


class CVProfileRow(SQLModel, table=True):
    __tablename__ = "cv_profile"

    id: int | None = Field(default=None, primary_key=True)
    name: str | None = None
    # PII: encrypted at rest.
    email: str | None = Field(default=None, sa_column=Column(EncryptedString))
    phone: str | None = Field(default=None, sa_column=Column(EncryptedString))
    linkedin: str | None = None
    github: str | None = None
    summary: str | None = None
    # Full CVProfile serialized + encrypted (contains raw resume text = PII).
    payload: str | None = Field(default=None, sa_column=Column(EncryptedString))
    # core.candidate.CandidateProfile (work authorization, compensation,
    # availability, preferences, opt-in demographics) serialized + encrypted.
    # NULL means the candidate hasn't answered anything yet.
    candidate_payload: str | None = Field(
        default=None, sa_column=Column(EncryptedString)
    )
    embedding: list | None = Field(default=None, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=utc_now, sa_type=UTCDateTime)


class ContactRow(SQLModel, table=True):
    __tablename__ = "contact"

    id: int | None = Field(default=None, primary_key=True)
    name: str
    role: str | None = None
    email: str | None = Field(default=None, sa_column=Column(EncryptedString))
    email_hash: str | None = Field(default=None, index=True)
    email_confidence: str = "unknown"
    email_verified: bool | None = None
    linkedin: str | None = None
    company_id: int | None = Field(default=None, foreign_key="company.id")
    source: str = ""
    confidence_score: float = 0.0
    created_at: datetime = Field(default_factory=utc_now, sa_type=UTCDateTime)


class EmailDraftRow(SQLModel, table=True):
    __tablename__ = "email_draft"

    id: int | None = Field(default=None, primary_key=True)
    subject: str
    body: str = Field(sa_column=Column(EncryptedString))
    recipient_email: str | None = Field(default=None, sa_column=Column(EncryptedString))
    recipient_name: str | None = None
    job_id: int | None = Field(default=None, foreign_key="job_posting.id")
    company: str = ""
    job_title: str = ""
    word_count: int = 0
    gmail_draft_id: str | None = None
    sent_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    created_at: datetime = Field(default_factory=utc_now, sa_type=UTCDateTime)


class ApplicationRow(SQLModel, table=True):
    __tablename__ = "application"
    __table_args__ = (
        UniqueConstraint("job_dedup_key", "cv_profile_id", name="uq_application"),
    )

    id: int | None = Field(default=None, primary_key=True)
    job_id: int | None = Field(default=None, foreign_key="job_posting.id")
    job_dedup_key: str = Field(default="", index=True)
    cv_profile_id: int | None = Field(default=None, foreign_key="cv_profile.id")
    status: ApplicationStatus = Field(default=ApplicationStatus.SAVED)
    applied_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    next_follow_up_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    notes: str | None = None
    created_at: datetime = Field(default_factory=utc_now, sa_type=UTCDateTime)
    updated_at: datetime = Field(default_factory=utc_now, sa_type=UTCDateTime)


class SuppressionRow(SQLModel, table=True):
    """Do-not-contact list. Matched by deterministic email hash."""

    __tablename__ = "suppression"

    id: int | None = Field(default=None, primary_key=True)
    email_hash: str = Field(index=True, unique=True)
    reason: str = "opt_out"
    created_at: datetime = Field(default_factory=utc_now, sa_type=UTCDateTime)
