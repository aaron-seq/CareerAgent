"""
Digest builder.

Assembles the top-matching, non-duplicate, non-ghost jobs into a digest that
can be rendered as Markdown (email/Slack) or RSS (feed readers). Pure and
deterministic; delivery lives in :mod:`core.alerting.emitters`.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime
from xml.sax.saxutils import escape

from ..matching import rank_jobs
from ..normalize import utc_now


@dataclass
class DigestItem:
    title: str
    company: str
    url: str | None
    score: float | None
    location: str | None = None
    salary: str | None = None


@dataclass
class Digest:
    items: list[DigestItem] = field(default_factory=list)
    generated_at: datetime = field(default_factory=utc_now)

    def to_markdown(self) -> str:
        if not self.items:
            return "# CareerAgent digest\n\nNo new matching jobs.\n"
        lines = ["# CareerAgent digest", ""]
        unscored = sum(it.score is None for it in self.items)
        if unscored:
            lines += [
                f"_{unscored} of these {len(self.items)} jobs have no current match "
                "score. Re-score matches in Pipeline._",
                "",
            ]
        for it in self.items:
            score = f" ({it.score:.0f}% match)" if it.score is not None else ""
            link = f"[{it.title}]({it.url})" if it.url else it.title
            lines.append(f"- **{link}** — {it.company}{score}")
            meta = " · ".join(m for m in [it.location, it.salary] if m)
            if meta:
                lines.append(f"  - {meta}")
        return "\n".join(lines) + "\n"

    def to_rss(self, feed_title: str = "CareerAgent Jobs", feed_link: str = "") -> str:
        # RSS 2.0 requires <link> on <channel>; fall back to the top item's
        # URL so feeds validate even when the caller has no site URL to pass.
        link = feed_link or next((it.url for it in self.items if it.url), "")
        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<rss version="2.0"><channel>',
            f"<title>{escape(feed_title)}</title>",
            f"<link>{escape(link)}</link>",
            "<description>Matched job postings from CareerAgent</description>",
        ]
        for it in self.items:
            title = f"{it.title} - {it.company}"
            parts.append("<item>")
            parts.append(f"<title>{escape(title)}</title>")
            if it.url:
                parts.append(f"<link>{escape(it.url)}</link>")
                parts.append(f"<guid>{escape(it.url)}</guid>")
            desc = f"{it.score:.0f}% match" if it.score is not None else ""
            parts.append(f"<description>{escape(desc)}</description>")
            parts.append("</item>")
        parts.append("</channel></rss>")
        return "".join(parts)


def build_digest(
    job_rows, limit: int = 10, stale: Collection[int | None] = ()
) -> Digest:
    """Top ``limit`` non-duplicate rows by match score.

    ``stale`` holds the ids whose stored score is out of date; those jobs are
    listed after the scored ones and carry no score.
    """
    candidates = rank_jobs(
        (r for r in job_rows if not getattr(r, "is_duplicate", False)), stale
    )
    items = []
    for row in candidates[:limit]:
        salary = None
        if row.salary_min:
            cur = row.salary_currency or ""
            salary = f"{cur}{int(row.salary_min):,}"
            if row.salary_max and row.salary_max != row.salary_min:
                salary += f"-{int(row.salary_max):,}"
        items.append(
            DigestItem(
                title=row.title,
                company=row.company_name,
                url=row.url,
                score=None if row.id in stale else row.match_score,
                location=row.location,
                salary=salary,
            )
        )
    return Digest(items=items)
