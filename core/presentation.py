"""
Pure presentation helpers for the UI layer.

Wording and formatting decisions live here rather than in ``app.py`` so they
can be unit-tested: how a match score is worded, when a salary is worth
showing, which risks to surface on a job card, what a technical failure means
for the person looking at it. No Streamlit imports and no
side effects -- every function is a function of its arguments, and each takes
the plain job dicts that ``core.facade.top_jobs`` returns.

Enrichment fields are tri-state (``None`` = unknown): only an explicit
``True`` produces a chip or a warning, so missing data never reads as a fact.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Iterable, Mapping, Optional, Tuple, Union
from urllib.parse import urlsplit

from .llm import LLMAdvice, LLMError
from .normalize import ensure_utc, utc_now

#: Ghost-risk score above which a posting is flagged (matches the Pipeline
#: "Hide likely ghost jobs" filter).
GHOST_RISK_THRESHOLD = 0.6

_CURRENCY_SYMBOLS = {"USD": "$", "GBP": "£", "EUR": "€"}


def format_salary(
    minimum: Optional[float],
    maximum: Optional[float] = None,
    currency: Optional[str] = None,
) -> Optional[str]:
    """``"$120k–150k"``, or ``None`` when there is nothing worth showing."""
    if not minimum and not maximum:
        return None
    code = (currency or "").upper()
    prefix = _CURRENCY_SYMBOLS.get(code) or (f"{code} " if code else "")

    def money(value: float) -> str:
        if value >= 1000 and value % 1000 == 0:
            return f"{int(value // 1000)}k"
        return f"{int(value):,}"

    if minimum and maximum and maximum != minimum:
        return f"{prefix}{money(minimum)}–{money(maximum)}"
    return f"{prefix}{money(minimum or maximum or 0)}"


def format_relative_date(
    value: Union[datetime, str, None], now: Optional[datetime] = None
) -> Optional[str]:
    """``"today"`` / ``"3 days ago"`` / ``"2 months ago"``.

    Accepts a datetime or an ISO string (as facade dicts carry it); naive
    values are treated as UTC and aware ones converted, so both conventions
    compare correctly. Unparseable input gives ``None`` rather than a guess.
    """
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    days = (ensure_utc(now or utc_now()) - ensure_utc(value)).days
    if days < 0:
        return "just posted"
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 7:
        return f"{days} days ago"
    if days < 30:
        weeks = days // 7
        return f"{weeks} week{'s' if weeks > 1 else ''} ago"
    months = days // 30
    return f"{months} month{'s' if months > 1 else ''} ago"


def match_quality(score: Optional[float]) -> Tuple[str, str]:
    """A word and a tone for a 0-100 match score; a bare '43%' means little."""
    if score is None:
        return "Unscored", "neutral"
    if score >= 75:
        return "Strong match", "good"
    if score >= 55:
        return "Good match", "good"
    if score >= 35:
        return "Fair match", "warn"
    return "Weak match", "bad"


def truncate(text: Optional[str], limit: int = 140) -> str:
    """Trim to a word boundary with an ellipsis."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0] or text[:limit]
    return f"{cut}…"


def job_chips(job: dict[str, Any], now: Optional[datetime] = None) -> list[str]:
    """The short facts worth showing on a job card, in priority order."""
    chips: list[str] = []
    if job.get("remote"):
        chips.append("Remote")
    if job.get("location"):
        chips.append(str(job["location"]))
    salary = format_salary(
        job.get("salary_min"), job.get("salary_max"), job.get("salary_currency")
    )
    if salary:
        chips.append(salary)
    posted = format_relative_date(job.get("date_posted"), now=now)
    if posted:
        chips.append(f"Posted {posted}")
    if job.get("sponsors_visa") is True:
        chips.append("Visa sponsor")
    return chips


def risk_notes(job: dict[str, Any]) -> list[str]:
    """Warnings worth surfacing before someone spends time applying."""
    notes = []
    ghost = job.get("ghost_score")
    if ghost is not None and ghost > GHOST_RISK_THRESHOLD:
        notes.append(f"Possible ghost job ({ghost:.0%} risk): stale or vague posting.")
    if job.get("had_layoffs") is True:
        notes.append("This employer had recent layoffs.")
    return notes


def amount_text(value: Optional[float]) -> str:
    """A stored pay amount as it was typed: ``130000``, not ``130000.0``."""
    if value is None:
        return ""
    return str(int(value)) if value == int(value) else str(value)


# --------------------------------------------------------------------------- #
# Failures, in words the person can act on
#
# Exception and validation text names libraries, fields and full request URLs
# (some carry API keys), so it stays off the screen.
# --------------------------------------------------------------------------- #

#: Field path in :class:`core.candidate.CandidateProfile` -> its form label.
_DETAIL_LABELS = {
    "location": "Current city or region",
    "websites": "Other portfolio websites",
    "work_authorization.country": "Country this work eligibility applies to",
    "work_authorization.authorized": "Authorized to work in that country",
    "work_authorization.requires_sponsorship": "Sponsorship",
    "work_authorization.visa_status": "Visa or immigration status",
    "compensation": "Pay",
    "compensation.target": "Expected pay",
    "compensation.minimum": "Minimum pay fallback",
    "compensation.currency": "Pay currency",
    "compensation.period": "Pay period",
    "availability.notice_period_weeks": "Notice period in weeks",
    "availability.earliest_start_date": "Earliest start date or availability",
    "preferences.open_to_relocation": "Open to relocation",
    "default_cover_note": "Reusable cover note",
    "demographics.pronouns": "Pronouns",
    "demographics.gender": "Gender",
    "demographics.ethnicity": "Ethnicity",
    "demographics.veteran_status": "Veteran status",
    "demographics.disability_status": "Disability status",
}


def _detail_advice(error: Mapping[str, Any]) -> str:
    kind = str(error.get("type", ""))
    limits = error.get("ctx") or {}
    if kind == "value_error":  # written for people by core.candidate
        return str(error.get("msg", "")).removeprefix("Value error, ").rstrip(".")
    if kind.startswith("int_"):
        return "enter a whole number, such as 4"
    if kind.startswith("float_") or kind == "finite_number":
        return "enter a number without commas or symbols, such as 45000"
    if kind == "greater_than_equal":
        return f"enter {limits.get('ge', 0):g} or more"
    if kind == "less_than_equal":
        return f"enter {limits.get('le', 0):g} or less"
    if kind == "string_too_long":
        return f"use at most {limits.get('max_length')} characters"
    if kind == "string_pattern_mismatch":  # the currency is the only pattern
        return "use a three-letter code in capitals, such as USD"
    return "check this answer and try again"


def application_details_problem(errors: Iterable[Mapping[str, Any]]) -> str:
    """Pydantic ``.errors()`` for the application details form, by form label."""
    problems = []
    for error in errors:
        path = ".".join(str(part) for part in error.get("loc", ()))
        label = _DETAIL_LABELS.get(path, "Application details")
        problems.append(f"{label}: {_detail_advice(error)}.")
    return " ".join(dict.fromkeys(problems))


def link_problem(url: str) -> Optional[str]:
    """Why a typed link cannot be opened, or ``None`` when it looks usable."""
    try:
        parsed = urlsplit((url or "").strip())
        usable = parsed.scheme in ("http", "https") and bool(parsed.hostname)
    except ValueError:
        usable = False
    if usable:
        return None
    return "Enter the full web link, starting with https://"


def discovery_problem(error: Optional[str]) -> str:
    """Next step after a careers page or job board gave no jobs."""
    text = (error or "").lower()
    if "robots.txt" in text:
        return (
            "This site asks automated tools not to read this page. Open it in your "
            "browser and use Paste Job Description instead."
        )
    if "json-ld" in text:
        return (
            "No job details could be read from this page. Try the link of a single "
            "posting, or use Paste Job Description."
        )
    if "no public feed" in text:
        return (
            "This company's job system cannot be read automatically. Open the "
            "posting and use Paste Job Description instead."
        )
    if "adzuna_app_id" in text:
        return (
            "Adzuna needs a free API key. Set ADZUNA_APP_ID and ADZUNA_APP_KEY in "
            "the .env file and restart the app, or choose another job board."
        )
    # "HTTP 404 from host" (feeds), "Client error '404 ..." or "429" (web pages)
    found = re.search(r"(?:^|http |error ')([45]\d\d)\b", text)
    status = found[1] if found else ""
    if status in ("401", "403") and "adzuna" in text:
        return (
            "Adzuna did not accept your API key. Check ADZUNA_APP_ID and "
            "ADZUNA_APP_KEY in the .env file, then restart the app."
        )
    if status in ("401", "403"):
        return (
            "This site refuses automated requests. Open it in your browser and use "
            "Paste Job Description instead."
        )
    if status == "404":
        return "That page or job board was not found. Check the link or board name."
    if status == "429":
        return "The site limits how often it can be asked. Wait a few minutes, then try again."
    return (
        "The site could not be read. Check the link and your connection, then try "
        "again in a few minutes, or use Paste Job Description."
    )


def _llm_failure(exc: Optional[BaseException]) -> Optional[LLMError]:
    """The model failure behind ``exc``, which callers often wrap in their own."""
    while exc is not None and not isinstance(exc, LLMError):
        exc = exc.__cause__ or exc.__context__
    return exc


def ai_problem(exc: Exception) -> str:
    """Next step after a failed AI request; never repeats the model's output."""
    failure = _llm_failure(exc)
    if isinstance(failure, LLMAdvice):
        return str(failure)
    return (
        "Try again. If it keeps failing, check the connection or choose another "
        "model in AI settings."
    )


def cv_import_problem(exc: Exception) -> str:
    """Next step after a CV import: another file, or another try at the model."""
    text = str(exc)
    if _llm_failure(exc) is None and ("too short" in text or "extract text" in text):
        return (
            "It holds too little text; a scanned PDF is only an image. Paste the "
            "text instead, or choose Build or edit a CV."
        )
    return ai_problem(exc)


#: ``ComplianceConfig`` field -> its label on the outreach form.
_SENDER_LABELS = {
    "sender_name": "Sender name",
    "sender_email": "Sender email",
    "postal_address": "Physical postal address",
    "unsubscribe": "Opt-out (URL or mailto:)",
}


def missing_sender_details(fields: Iterable[str]) -> str:
    """Which sender details are empty or unusable, by form label."""
    labels = ", ".join(_SENDER_LABELS.get(field, "sender details") for field in fields)
    return f"Complete these sender details first: {labels}."


def outreach_problem(reason: str) -> str:
    """Explain why the outreach gate refused a draft."""
    text = reason.lower()
    if "suppression" in text:
        return (
            "This person opted out: their address is on your suppression list, so "
            "no outreach to it is allowed."
        )
    if "no recipient" in text:
        return "Add a recipient email first."
    if "lia" in text:
        return "Fill in the LIA purpose: why contacting this person is reasonable."
    if "invalid syntax" in text:
        return "The recipient email is not a valid email address."
    if "no mx record" in text:
        return "The recipient's email domain does not accept mail. Check the address."
    if "mx lookup" in text:
        return (
            "The recipient's email domain could not be checked. Connect to the "
            "internet, then try again."
        )
    if "send cap" in text:
        return (
            "The outreach limit was reached: 25 drafts a day, at least 30 seconds "
            "apart. Wait, then try again."
        )
    return "This draft could not be cleared for outreach. Review its details."
