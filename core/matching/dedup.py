"""
Collapse duplicate postings.

The same role often appears on 3-4 boards (Greenhouse + LinkedIn + Indeed +
an aggregator). We collapse them with a two-tier rule:

1. exact match on the normalized ``dedup_key`` (title|company|location), then
2. a fuzzy fallback -- same normalized company and the same title words, apart
   from their order and small differences in spelling.

Either way the full locations must agree. Hiding a separate vacancy costs its
apply link, showing a duplicate costs a glance, so an unknown location matches
only another unknown one and unqualified "Remote" is not "Remote - US".

The earliest-seen row wins as canonical; the rest are flagged duplicates
pointing at it.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import zip_longest

from rapidfuzz import fuzz

from ..normalize import location_scope, normalize_company_name, normalize_title

# Boards write either form after the city ("Austin, TX" / "Austin, Texas").
_US_STATES = {
    code: name.replace("_", " ").split()
    for code, name in (
        entry.split("=")
        for entry in (
            "al=alabama ak=alaska az=arizona ar=arkansas ca=california co=colorado "
            "ct=connecticut de=delaware dc=district_of_columbia fl=florida ga=georgia "
            "hi=hawaii id=idaho il=illinois in=indiana ia=iowa ks=kansas ky=kentucky "
            "la=louisiana me=maine md=maryland ma=massachusetts mi=michigan "
            "mn=minnesota ms=mississippi mo=missouri mt=montana ne=nebraska nv=nevada "
            "nh=new_hampshire nj=new_jersey nm=new_mexico ny=new_york "
            "nc=north_carolina nd=north_dakota oh=ohio ok=oklahoma or=oregon "
            "pa=pennsylvania ri=rhode_island sc=south_carolina sd=south_dakota "
            "tn=tennessee tx=texas ut=utah vt=vermont va=virginia wa=washington "
            "wv=west_virginia wi=wisconsin wy=wyoming"
        ).split()
    )
}

#: ``core.normalize.location_scope`` with state codes written out.
_Place = tuple[bool, tuple[str, ...]]


@dataclass
class DedupItem:
    id: int
    title: str
    company: str
    location: str | None
    dedup_key: str


@dataclass
class _Rep:
    id: int
    dedup_key: str
    norm_company: str
    norm_title: str
    place: _Place


def _place(location: str | None) -> _Place:
    remote, words = location_scope(location)
    if remote or not words:
        return remote, words
    rest = [part for word in words[1:] for part in _US_STATES.get(word, [word])]
    return False, (words[0], *rest)


def _shared_place(a: _Place, b: _Place) -> _Place | None:
    """The more precise of two places that agree, or None if they may differ.

    A city agrees with the same city plus its region or country. Remote regions
    have to be equal: "US" and "California" are different hiring scopes.
    """
    if a == b:
        return a
    (a_remote, a_words), (b_remote, b_words) = a, b
    if a_remote or b_remote or not a_words or not b_words:
        return None
    short, full = sorted((a_words, b_words), key=len)
    if short[0] == full[0] and Counter(short) <= Counter(full):
        return False, full
    return None


def _similar_title(a: str, b: str, threshold: int) -> bool:
    """Whether two normalized titles are spellings of one.

    The same words in any order, each spelled alike. Comparing whole titles
    would call "Engineer I" and "Engineer II" one job, or "C" and "C#". In other
    scripts even one character of a word can make another job.
    """
    if a == b:
        return True
    pairs = list(zip_longest(sorted(a.split()), sorted(b.split()), fillvalue=""))
    return (a + b).isascii() and all(fuzz.ratio(x, y) >= threshold for x, y in pairs)


def compute_duplicates(items: list[DedupItem], threshold: int = 90) -> dict[int, int]:
    """Map each duplicate item id -> the canonical item id it collapses into."""
    reps: list[_Rep] = []
    mapping: dict[int, int] = {}
    for it in sorted(items, key=lambda x: x.id):
        nc = normalize_company_name(it.company)
        nt = normalize_title(it.title)
        here = _place(it.location)
        for rep in reps:
            place = _shared_place(rep.place, here)
            if place is None:
                continue
            if rep.dedup_key == it.dedup_key or (
                rep.norm_company == nc and _similar_title(rep.norm_title, nt, threshold)
            ):
                mapping[it.id] = rep.id
                # Later rows must agree with every row collapsed here, or
                # "San Jose" would join San Jose, CA and San Jose, Costa Rica.
                rep.place = place
                break
        else:
            reps.append(
                _Rep(
                    id=it.id,
                    dedup_key=it.dedup_key,
                    norm_company=nc,
                    norm_title=nt,
                    place=here,
                )
            )
    return mapping


class DedupService:
    """Recompute duplicate flags across all stored jobs."""

    def __init__(self, session):
        from ..db.repository import JobRepository

        self.session = session
        self.jobs = JobRepository(session)

    def run(self, threshold: int = 90) -> int:
        """Flag duplicates in the DB. Returns the number of duplicates found."""
        rows = self.jobs.list(include_duplicates=True)
        items = [
            DedupItem(
                id=r.id,
                title=r.title,
                company=r.company_name,
                location=r.location,
                dedup_key=r.dedup_key,
            )
            for r in rows
        ]
        mapping = compute_duplicates(items, threshold=threshold)
        for row in rows:
            if row.id in mapping:
                row.is_duplicate = True
                row.canonical_job_id = mapping[row.id]
            else:
                row.is_duplicate = False
                row.canonical_job_id = None
            self.session.add(row)
        self.session.flush()
        return len(mapping)
