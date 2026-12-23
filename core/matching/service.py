"""DB-facing matching service: score stored jobs against a CV and persist.

Scores live on shared job rows, so each one records what it was computed from:
``match_explanation["provenance"]`` holds the scoring version, the embedder, a
fingerprint of the CV and a hash of the scored job content. A score whose
provenance is absent or no longer matches is out of date and must not be shown,
filtered or ranked as the current match.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable
from typing import Any

from ..db.crypto import deterministic_hash
from ..db.repository import JobRepository, row_to_job
from ..db.tables import JobPostingRow
from ..models import CVProfile, JobPosting
from ..normalize import ensure_utc, utc_now
from .embeddings import Embedder, get_embedder
from .scoring import SCORING_VERSION, score_job

# Never read by scoring. Excluding (rather than listing what is read) means a
# future CV field invalidates scores by default instead of being missed.
_UNSCORED_CV_FIELDS = {
    "name",
    "email",
    "phone",
    "linkedin",
    "github",
    "portfolio",
    "raw_text",
}


def cv_fingerprint(cv: CVProfile) -> str:
    """Fingerprint of the CV content that matching can depend on.

    Keyed with the local encryption secret, because a plain hash stored beside
    the jobs would let anyone holding the database confirm a guessed CV. It is
    still derived from personal data: compare it, never log or display it.
    """
    content = cv.model_dump(mode="json", exclude=_UNSCORED_CV_FIELDS)
    return deterministic_hash(json.dumps(content, sort_keys=True))[:16]


def job_fingerprint(job: JobPosting) -> str:
    """Hash of the (public) posting fields that matching reads."""
    content = [
        job.title,
        job.company,
        job.description,
        job.requirements,
        job.nice_to_have,
        job.tech_stack,
    ]
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()[:16]


def _provenance(row: JobPostingRow) -> dict[str, Any]:
    explanation = row.match_explanation
    stored = explanation.get("provenance") if isinstance(explanation, dict) else None
    return stored if isinstance(stored, dict) else {}


def stale_reason(row: JobPostingRow, cv_key: str | None) -> str | None:
    """Why a stored score is not current for ``cv_key``, in words for the UI.

    ``None`` means the score is current, or that the job was never scored.
    """
    if row.match_score is None:
        return None
    if cv_key is None:
        return "No CV is active, so there is nothing to match this job against."
    stored = _provenance(row)
    if not stored:
        return "Scored before CareerAgent recorded which CV and posting were used."
    if stored.get("version") != SCORING_VERSION:
        return "Scored with an earlier version of the matching method."
    if stored.get("cv") != cv_key:
        return "Scored against a different or since edited CV."
    if stored.get("job") != job_fingerprint(row_to_job(row)):
        return "The posting changed after it was scored."
    return None


def stale_scores(
    rows: Iterable[JobPostingRow], cv_key: str | None
) -> dict[int | None, str]:
    """Reason per job id, for the rows whose stored score is out of date."""
    reasons = {row.id: stale_reason(row, cv_key) for row in rows}
    return {job_id: reason for job_id, reason in reasons.items() if reason}


def last_scored_cv(rows: Iterable[JobPostingRow]) -> str | None:
    """Fingerprint behind the newest score, for callers with no active CV.

    A scheduled digest has no session to ask, so the CV of the last re-score is
    the only context it can honestly claim.
    """
    newest = max(
        (_provenance(row) for row in rows),
        key=lambda stored: str(stored.get("scored_at", "")),
        default={},
    )
    return newest.get("cv")


def rank_jobs(
    rows: Iterable[JobPostingRow], stale: Collection[int | None] = ()
) -> list[JobPostingRow]:
    """Best current score first, then newest posting; ties keep insertion order.

    Jobs without a current score follow the scored ones.
    """

    def key(row: JobPostingRow) -> tuple[bool, float, float, int]:
        score = None if row.id in stale else row.match_score
        posted = ensure_utc(row.date_posted).timestamp() if row.date_posted else None
        return (
            score is None,
            -(score or 0.0),
            float("inf") if posted is None else -posted,
            row.id or 0,
        )

    return sorted(rows, key=key)


class ScoringService:
    """Score every non-duplicate job against a CV, storing score + explanation."""

    def __init__(self, session, embedder: Embedder | None = None):
        self.session = session
        self.jobs = JobRepository(session)
        self.embedder = embedder or get_embedder()

    def score_all(self, cv: CVProfile) -> int:
        """Bring every non-duplicate job's score up to date.

        Jobs already scored from the same inputs are left alone. Returns the
        number of jobs that now hold a current score.
        """
        rows = self.jobs.list(include_duplicates=False)
        cv_key = cv_fingerprint(cv)
        embedder = type(self.embedder).__name__
        for row in rows:
            if (
                row.match_score is not None
                and _provenance(row).get("embedder") == embedder
                and stale_reason(row, cv_key) is None
            ):
                continue
            job = row_to_job(row)
            explanation = score_job(cv, job, embedder=self.embedder)
            row.match_score = explanation.score
            row.match_explanation = {
                **explanation.to_dict(),
                "provenance": {
                    "version": SCORING_VERSION,
                    "embedder": embedder,
                    "cv": cv_key,
                    "job": job_fingerprint(job),
                    "scored_at": utc_now().isoformat(),
                },
            }
            self.session.add(row)
        self.session.flush()
        return len(rows)
