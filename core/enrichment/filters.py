"""
Job filters: predicates and helpers to narrow a set of postings.

Operate on domain :class:`~core.models.JobPosting` objects (or anything with
``title``/``description``/``remote``) so they're reusable in the UI, digests,
and the pipeline.
"""

from __future__ import annotations

import re
import unicodedata

_NEW_GRAD = re.compile(
    r"\b(new ?grad|graduate|entry[- ]level|junior|early career)\b", re.I
)
_INTERN = re.compile(r"\b(intern|internship|co[- ]?op)\b", re.I)
_SENIOR = re.compile(r"\b(senior|staff|principal|lead|manager|director)\b", re.I)

_ACCENTS = re.compile(r"[\u0300-\u036f]+")


def _fold(text: str) -> str:
    """Drop case, width and accent differences: "zurich" finds "Zürich"."""
    if text.isascii():
        return text.casefold()
    return _ACCENTS.sub("", unicodedata.normalize("NFKD", text).casefold())


def matches_words(query: str, *fields: str | None) -> bool:
    """True if every word of ``query`` occurs somewhere in ``fields``.

    A plain text search, like a page's find box: words may be in any order, in
    different fields or inside longer words ("java" also finds "JavaScript").
    It says nothing about skill requirements. An empty query matches all.
    """
    text = _fold("\n".join(field for field in fields if field))
    return all(word in text for word in re.split(r"[\s,;]+", _fold(query)))


def is_new_grad(title: str, description: str = "") -> bool:
    """New-grad/entry-level, and not simultaneously a senior role."""
    text = f"{title} {description}"
    if _SENIOR.search(title):
        return False
    return bool(_NEW_GRAD.search(text))


def is_internship(title: str, description: str = "") -> bool:
    return bool(_INTERN.search(f"{title} {description}"))


def filter_by_min_score(jobs, threshold: float):
    """Keep jobs with a match_score >= threshold (rows expose match_score)."""
    return [j for j in jobs if (getattr(j, "match_score", None) or 0) >= threshold]


def filter_remote(jobs):
    return [j for j in jobs if getattr(j, "remote", False)]


def exclude_ghosts(jobs, max_ghost_score: float = 0.6):
    return [
        j for j in jobs if (getattr(j, "ghost_score", None) or 0) <= max_ghost_score
    ]
