"""
Explainable resume <-> job matching.

Combines two signals into a 0-100 score:

* **semantic** cosine similarity between the CV and job embeddings, and
* **keyword** overlap between the job's required skills and the CV's skills.

What counts as a skill is decided by the vocabulary in
:mod:`core.resume.assessment`. A posting where nothing is recognized is scored
on similarity alone and says so in ``note``.

The result carries the matched and missing keywords so the UI can explain *why*
a job scored the way it did -- never a bare number.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from rapidfuzz import fuzz

from ..models import CVProfile, JobPosting
from .embeddings import Embedder, cosine_similarity, get_embedder, tokenize

# Stored with every score. Bump it whenever the same CV and posting would score
# or explain differently, so earlier results read as out of date.
SCORING_VERSION = 2

# Weighting of the two signals in the final score.
_SEMANTIC_WEIGHT = 0.6
_KEYWORD_WEIGHT = 0.4

_NO_SKILLS_NOTE = (
    "No recognized skills in this posting, so the score reflects overall text "
    "similarity only."
)


def _cv_text(cv: CVProfile) -> str:
    parts = [cv.summary or "", " ".join(cv.skills)]
    for exp in cv.experiences:
        parts.append(f"{exp.title} {exp.company}")
        parts.extend(exp.achievements)
        parts.extend(exp.technologies)
    for proj in cv.projects:
        parts.append(f"{proj.name} {proj.description}")
        parts.extend(proj.technologies)
    parts.extend(cv.education)
    return "\n".join(p for p in parts if p)


def _job_text(job: JobPosting) -> str:
    parts = [job.title, job.description]
    parts.extend(job.requirements)
    parts.extend(job.nice_to_have)
    parts.extend(job.tech_stack)
    return "\n".join(p for p in parts if p)


def _listed_skill_tokens(cv: CVProfile) -> set[str]:
    listed = list(cv.skills)
    for exp in cv.experiences:
        listed.extend(exp.technologies)
    for proj in cv.projects:
        listed.extend(proj.technologies)
    return {token for skill in listed for token in tokenize(skill)}


def _misspells(tokens: set[str], keyword: str, threshold: int = 88) -> bool:
    """True if a listed CV skill is the keyword with a typo or plural.

    Single words only, and not short ones: one edit turns "rust" into "rusty",
    and whole phrases put "product management" next to "project management".
    """
    return len(keyword) > 4 and any(
        fuzz.ratio(keyword, token) >= threshold for token in tokens
    )


@dataclass
class MatchExplanation:
    score: float = 0.0
    semantic: float = 0.0
    keyword_overlap: float = 0.0
    matched_keywords: list[str] = field(default_factory=list)
    missing_keywords: list[str] = field(default_factory=list)
    note: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def score_job(
    cv: CVProfile, job: JobPosting, embedder: Embedder | None = None
) -> MatchExplanation:
    """Score a job against a CV, with an explanation."""
    # Deferred: core.resume imports this module for tailoring.
    from ..resume.assessment import candidate_skills, job_skills

    embedder = embedder or get_embedder()

    cv_vec = embedder.embed(_cv_text(cv))
    job_vec = embedder.embed(_job_text(job))
    semantic = max(0.0, cosine_similarity(cv_vec, job_vec))  # clamp negatives

    keywords = sorted(job_skills(job, include_nice_to_have=True))
    evidence = candidate_skills(cv, keywords)
    tokens = _listed_skill_tokens(cv)
    matched = [k for k in keywords if k in evidence or _misspells(tokens, k)]
    missing = [k for k in keywords if k not in matched]
    keyword_overlap = (len(matched) / len(keywords)) if keywords else 0.0

    # Without recognized skills there is no overlap to weigh. Counting it as
    # zero would claim the CV has none of them and cap such roles at 60.
    combined = _SEMANTIC_WEIGHT * semantic + _KEYWORD_WEIGHT * keyword_overlap
    final = 100.0 * (combined if keywords else semantic)
    return MatchExplanation(
        score=round(final, 1),
        semantic=round(semantic, 4),
        keyword_overlap=round(keyword_overlap, 4),
        matched_keywords=matched,
        missing_keywords=missing,
        note=None if keywords else _NO_SKILLS_NOTE,
    )
