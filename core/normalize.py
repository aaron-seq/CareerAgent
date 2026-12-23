"""
Normalization helpers shared across ingestion, dedup, and tracking.

A *dedup key* is a stable, lowercased fingerprint of (title, company,
location) used to collapse the same role seen on multiple boards and to
prevent duplicate applications.

Timestamps follow one convention repo-wide: **timezone-aware datetimes in
UTC** (ADR 0008). :func:`utc_now` is the single producer of "now" and
:func:`ensure_utc` is the boundary coercion for datetimes arriving from
anywhere else -- ``dateutil``-parsed board dates (aware only when the source
string carries an offset), caller-supplied ``now``/``as_of`` arguments, and
rows reloaded from a store that kept no offset. A naive value is taken to
already hold UTC; an aware one is converted, never merely relabelled.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime

_WS = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^a-z0-9 ]+")
# Common company suffixes that add noise to matching.
_COMPANY_SUFFIXES = {
    "inc",
    "incorporated",
    "llc",
    "ltd",
    "limited",
    "corp",
    "corporation",
    "co",
    "gmbh",
    "plc",
    "sa",
    "ag",
    "bv",
    "the",
}
# A letter outside the Latin blocks (and outside symbols such as "Ⅱ" or "™").
# Only text that has one is folded; Latin text keeps the keys already stored.
_OTHER_SCRIPT = re.compile(
    r"[^\W\d_\u0000-\u036f\u1d00-\u1eff\u2000-\u2bff\u2c60-\u2c7f\ufb00-\ufb06]"
)

# Phrases meaning "from anywhere"; what is left of the text is the region, if any.
_REMOTE = re.compile(
    r"\b(?:work(?:ing)? from (?:home|anywhere)|remote\w*|anywhere|worldwide|wfh)\b"
)
# "Remote in the US": only a plain "in" after the phrase is dropped, because
# "Remote, IN" names a state.
_REMOTE_IN = re.compile(
    r"\b(remote\w*|anywhere|home|wfh)\s+(?:in|within|from)\s+(?=\w)"
)
# Words around "remote" that name no place.
_NOT_A_REGION = frozenset(
    "the and fully 100 only first friendly based position role job work global "
    "globally world".split()
)
_REGION_ALIASES = (
    (re.compile(r"\b(?:united states(?: of america)?|u ?s(?: ?a)?)\b"), "us"),
    (re.compile(r"\b(?:united kingdom|great britain|u ?k|gb)\b"), "uk"),
    (re.compile(r"\b(?:european union|e ?u)\b"), "eu"),
)


def utc_now() -> datetime:
    """Current time as an aware UTC datetime.

    The replacement for ``datetime.utcnow()``, which is deprecated and returns
    a naive value. The storage layer (``core.db.tables.UTCDateTime``) persists
    and returns aware UTC, so values from here compare cleanly with rows read
    back from the database.
    """
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    """Coerce a datetime to the aware-UTC convention.

    Naive values are assumed to hold UTC already and get ``tzinfo=UTC``
    attached (no shift). Aware values are *converted* to UTC, so midnight
    +05:30 becomes 18:30 UTC the previous day rather than midnight UTC.
    Idempotent, and safe to call on either side of every comparison or
    subtraction -- mixing naive and aware values raises ``TypeError``.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _clean(text: str) -> str:
    text = _NON_ALNUM.sub(" ", text.lower())
    return _WS.sub(" ", text).strip()


def _fold(text: str) -> str:
    """Lowercase words of any script, without accents or punctuation.

    :func:`_clean` keeps ASCII only, which turns "東京" and "大阪" into the same
    empty text and "Zürich" into "z rich".
    """
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    # Accents only: the marks of other scripts are part of the word.
    plain = unicodedata.normalize("NFC", re.sub("[\u0300-\u036f]", "", decomposed))
    return " ".join(
        "".join(
            char if char.isalnum() or unicodedata.category(char)[0] == "M" else " "
            for char in plain
        ).split()
    )


def normalize_company_name(name: str) -> str:
    """Lowercase, strip punctuation and common corporate suffixes.

    A name in another script, of which nothing would be left, is kept.
    """
    name = name or ""
    for text in (_clean(name), _fold(name) if _OTHER_SCRIPT.search(name) else ""):
        if words := [w for w in text.split() if w not in _COMPANY_SUFFIXES]:
            return " ".join(words)
    return ""


def normalize_title(title: str) -> str:
    """Lowercase job title with punctuation collapsed.

    "C++" and "C#" are written out, since the signs would be lost and leave "C".
    """
    title = title or ""
    text = re.sub(r"(?<=[a-zａ-ｚ])[+＋]{2}", "plusplus", title.lower())
    text = re.sub(r"(?<![a-zａ-ｚ])([a-zａ-ｚ])[#＃♯]", r"\1sharp", text)
    return _fold(text) if _OTHER_SCRIPT.search(title) else _clean(text)


def normalize_location(location: str | None) -> str:
    """The location part of the dedup key.

    A remote role keeps the region it is limited to: the US and the UK role of
    one title are separate vacancies. Keys are stored, so changing any result
    needs a migration that recomputes them (see revision 8e41b7c03f9a).
    """
    remote, words = location_scope(location)
    if remote:
        return " ".join(["remote", *words])
    # Keep only the first locality token group (city) to be forgiving of
    # "San Francisco, CA, USA" vs "San Francisco".
    location = location or ""
    text = _fold(location) if _OTHER_SCRIPT.search(location) else _clean(location)
    return " ".join(text.split()[:2])


def location_scope(location: str | None) -> tuple[bool, tuple[str, ...]]:
    """``(is_remote, place words)`` with nothing truncated.

    ``(False, ())`` means unknown and ``(True, ())`` means remote without a
    stated region. Remote regions are sorted, since their order varies by
    source ("US Remote", "Remote - US").
    """
    text = _fold(_REMOTE_IN.sub(r"\1 ", (location or "").casefold()))
    for pattern, name in _REGION_ALIASES:
        text = pattern.sub(name, text)
    text, remote = _REMOTE.subn(" ", text)
    words = text.split()
    if not remote:
        return False, tuple(words)
    return True, tuple(sorted({w for w in words if w not in _NOT_A_REGION}))


def compute_dedup_key(title: str, company: str, location: str | None = None) -> str:
    """Stable fingerprint used to collapse duplicate postings."""
    return "|".join(
        [
            normalize_title(title),
            normalize_company_name(company),
            normalize_location(location),
        ]
    )
