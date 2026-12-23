"""
Salary parsing and enrichment.

Turns free-text salary strings ("$180K - $220K", "£60,000", "₹12-18 lakhs")
into structured (min, max, currency), and backfills ``salary_min/max`` on job
rows whose source only gave a ``salary_range`` string.

A wrong number misleads someone deciding whether to apply, and the original
text stays on the row. So a string is read only when every word of it is
understood; anything else ("$5M funding", "5+ years") gives nothing. Amounts
are reported as stated: "$50/hour" is 50, never an invented annual sum.
"""

from __future__ import annotations

import re

_CODES = "USD GBP EUR CAD AUD INR NZD SGD HKD CHF JPY SEK NOK DKK PLN".split()
# What stands before "$"; "CA$" is how Ashby writes Canadian pay.
_DOLLARS = {"US": "USD", "C": "CAD", "CA": "CAD", "A": "AUD", "NZ": "NZD"}
_DOLLARS |= {"S": "SGD", "HK": "HKD"}
_SYMBOLS = {"£": "GBP", "€": "EUR", "₹": "INR"}
# The "K" in "80K$" belongs to the amount.
_CURRENCY = re.compile(
    rf"(?<![A-Z])(?!K\$)[A-Z]{{1,3}}\$|[$£€₹]|\b(?:{'|'.join(_CODES)})\b"
)

_UNITS = {"K": 1e3, "L": 1e5, "LPA": 1e5, "LAKH": 1e5, "LAC": 1e5, "CRORE": 1e7}
_AMOUNT = r"(\d+(?:[., '’]\d+)*)\s*(?:(K|LPA|LAKH|LAC|L|CRORE)S?\b)?"
_PERIOD = (
    r"(?:(?:/|PER|AN?)\s*(?:HOUR|HR|DAY|WEEK|MONTH|MO|YEAR|YR|ANNUM)\b"
    r"|HOURLY|DAILY|WEEKLY|MONTHLY|YEARLY|ANNUALLY|P\.?A\b)"
)
_FILLER = (
    r"(?:SALARY|COMPENSATION|PAY|RANGE|BASE|OTE|GROSS|ANNUAL|DOE|BETWEEN|[ :(),.~])"
)
_EXTRAS = r"(?:(?:\+|PLUS|AND|&|,)\s*(?:EQUITY|BONUS|BENEFITS|COMMISSION)\b)"
#: One amount or range, once the currency is taken out, and nothing unexplained.
_SALARY = re.compile(
    rf"{_FILLER}*(UP TO|FROM)?\s*{_AMOUNT}"
    rf"(?:\s*{_PERIOD}?\s*(?:[-–—]|TO|AND)\s*{_AMOUNT})?"
    rf"(\+)?(?:{_PERIOD}|{_FILLER}|{_EXTRAS})*"
)

Salary = tuple[float | None, float | None, str | None]


def _number(text: str) -> float | None:
    """Read "100,000", "8,00,000", "60.000,50", "100'000", "60 000" or "60.5"."""
    match = re.fullmatch(
        r"(\d{1,3}(?:[., '’]\d{2,3})*[., '’]\d{3}|\d+)(?:[.,](\d{1,2}))?", text
    )
    if match is None:
        return None
    return float(f"{re.sub(r'[^0-9]', '', match[1])}.{match[2] or 0}")


def _currencies(text: str) -> set[str | None]:
    """Every currency the text names; None stands for an unfamiliar "$" ("R$").

    A bare "$" is the US dollar unless another dollar is named.
    """
    found: set[str | None] = set()
    marks = [mark.removesuffix("$") for mark in _CURRENCY.findall(text)]
    for mark in filter(None, marks):
        code = mark if mark in _CODES else None
        found.add(_SYMBOLS.get(mark) or _DOLLARS.get(mark) or code)
    if "" in marks and not found & set(_DOLLARS.values()):
        found.add("USD")
    return found


def _read(text: str) -> Salary | None:
    currencies = _currencies(text)
    match = _SALARY.fullmatch(_CURRENCY.sub(" ", text).strip())
    if match is None or len(currencies) > 1:
        return None
    bound, first, first_unit, second, second_unit, plus = match.groups()
    low, high = _number(first), _number(second or first)
    if not low or not high:
        return None
    if second and low < high < 1000:  # "60-80K": a unit written once covers both
        first_unit = first_unit or second_unit
        second_unit = second_unit or first_unit
    low *= _UNITS.get(first_unit, 1)
    high *= _UNITS.get(second_unit if second else first_unit, 1)
    low, high = min(low, high), max(low, high)

    if not currencies and (not second or low < 10_000):
        return None  # "401k", "2024-2025"
    if high > 20 * low or high > 1e9:
        return None  # "$100-$20k": no way to tell which bound is meant
    currency = currencies.pop() if currencies else None
    if bound == "UP TO":
        return None, high, currency
    if bound == "FROM" or plus:
        return low, None if low == high else high, currency
    return low, high, currency


def parse_salary(text: str) -> Salary:
    """Parse a salary string into (min, max, currency). Any part may be None.

    All three are None unless exactly one amount or range is understood. "Up to
    $120k" has no minimum and "$80k+" no maximum.
    """
    # Boards list separate facts between bullets. The field is a short summary;
    # the limit keeps a source that puts a whole page there from being costly,
    # and the part it cuts through is dropped, since it may end inside a number.
    text = text or ""
    parts = re.split(r"[•;\n]", text[:500].upper())
    if len(text) > 500:
        parts.pop()
    found = {salary for part in parts if (salary := _read(" ".join(part.split())))}
    return found.pop() if len(found) == 1 else (None, None, None)


class SalaryEnricher:
    """Derive the structured salary of rows whose source gave only text.

    No source provides both, so where there is text it is the origin of the
    stored numbers. They are derived again on every refresh, which also repairs
    what an earlier version misread.
    """

    def enrich(self, session) -> int:
        from ..db.repository import JobRepository

        repo = JobRepository(session)
        updated = 0
        for row in repo.list(include_duplicates=True):
            text = (row.extra or {}).get("salary_range")
            if not text:
                continue
            salary = parse_salary(text)
            if salary != (row.salary_min, row.salary_max, row.salary_currency):
                row.salary_min, row.salary_max, row.salary_currency = salary
                session.add(row)
                updated += 1
        session.flush()
        return updated
