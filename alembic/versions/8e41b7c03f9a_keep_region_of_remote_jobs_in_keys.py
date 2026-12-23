"""tell more jobs apart by their key, and move applications along

Revision ID: 8e41b7c03f9a
Revises: 5d2f8a4c7b16
Create Date: 2026-12-23 12:00:00

Data only. In the job key every remote location used to become "remote", other
locations lost all but two words, "C++" and "C#" became "c", and text in other
scripts became nothing, so an application to one role counted as one to another.
Keys are computed again from each job's own title, company and location; keys of
other Latin text do not change.

All employers in other scripts shared one company row with an empty normalized
name. It becomes the row of the employer whose name it shows, with its hidden
flag; the app gives the others their own row on the next refresh.

The key is copied into applications, which follow the job they belong to. These
keep what they have:

- an application whose job is gone, or that was made under another title,
  company or location than its job has now: its full place cannot be known;
- one whose new key another application of the same CV already has (only possible
  when two spellings of plain "remote", such as "Worldwide", become equal).

The key was also the source id of jobs pasted without a URL, so a second posting
with the same key replaced the first. Those ids become NULL; the app then
compares the full title and location. Downgrade does not bring them back.

Downgrade computes the older keys the same way. One CV may by then have
applications to one role in several places, and the older key allows only one:
the others keep the newer key, which older code does not recognize as a
duplicate. No row is removed in either direction.
"""

import re
import unicodedata
from collections.abc import Callable, Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "8e41b7c03f9a"
down_revision: str | None = "5d2f8a4c7b16"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_job = sa.table(
    "job_posting",
    sa.column("id", sa.Integer),
    sa.column("source", sa.String),
    sa.column("source_id", sa.String),
    sa.column("title", sa.String),
    sa.column("company_name", sa.String),
    sa.column("location", sa.String),
    sa.column("dedup_key", sa.String),
)
_company = sa.table(
    "company",
    sa.column("id", sa.Integer),
    sa.column("name", sa.String),
    sa.column("normalized_name", sa.String),
)
_application = sa.table(
    "application",
    sa.column("id", sa.Integer),
    sa.column("job_id", sa.Integer),
    sa.column("job_dedup_key", sa.String),
    sa.column("cv_profile_id", sa.Integer),
)

# Frozen copies of core.normalize: a migration must not change when it does.
_COMPANY_SUFFIXES = set(
    "inc incorporated llc ltd limited corp corporation co gmbh plc sa ag bv the".split()
)
_OTHER_SCRIPT = re.compile(
    r"[^\W\d_\u0000-\u036f\u1d00-\u1eff\u2000-\u2bff\u2c60-\u2c7f\ufb00-\ufb06]"
)
_REMOTE = re.compile(
    r"\b(?:work(?:ing)? from (?:home|anywhere)|remote\w*|anywhere|worldwide|wfh)\b"
)
_REMOTE_IN = re.compile(
    r"\b(remote\w*|anywhere|home|wfh)\s+(?:in|within|from)\s+(?=\w)"
)
_NOT_A_REGION = set(
    "the and fully 100 only first friendly based position role job work global "
    "globally world".split()
)
_REGION_ALIASES = (
    (r"\b(?:united states(?: of america)?|u ?s(?: ?a)?)\b", "us"),
    (r"\b(?:united kingdom|great britain|u ?k|gb)\b", "uk"),
    (r"\b(?:european union|e ?u)\b", "eu"),
)


def _clean(text: str | None) -> list[str]:
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).split()


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    plain = unicodedata.normalize("NFC", re.sub("[\u0300-\u036f]", "", decomposed))
    return " ".join(
        "".join(
            char if char.isalnum() or unicodedata.category(char)[0] == "M" else " "
            for char in plain
        ).split()
    )


def _old_location(location: str | None) -> str:
    words = _clean(location)
    text = " ".join(words)
    if "remote" in text or "anywhere" in text:
        return "remote"
    return " ".join(words[:2])


def _new_location(location: str | None) -> str:
    location = location or ""
    text = _fold(_REMOTE_IN.sub(r"\1 ", location.casefold()))
    for pattern, name in _REGION_ALIASES:
        text = re.sub(pattern, name, text)
    text, remote = _REMOTE.subn(" ", text)
    if not remote:
        other = _OTHER_SCRIPT.search(location)
        return _fold(location) if other else " ".join(_clean(location))
    return " ".join(["remote", *sorted(set(text.split()) - _NOT_A_REGION)])


def _old_company(name: str) -> str:
    return " ".join(w for w in _clean(name) if w not in _COMPANY_SUFFIXES)


def _new_company(name: str) -> str:
    old = _old_company(name)
    if old or not _OTHER_SCRIPT.search(name):
        return old
    return " ".join(w for w in _fold(name).split() if w not in _COMPANY_SUFFIXES)


def _new_title(title: str) -> str:
    text = re.sub(r"(?<=[a-zａ-ｚ])[+＋]{2}", "plusplus", title.lower())
    text = re.sub(r"(?<![a-zａ-ｚ])([a-zａ-ｚ])[#＃♯]", r"\1sharp", text)
    return _fold(text) if _OTHER_SCRIPT.search(title) else " ".join(_clean(text))


def _old_key(job: Any) -> str:
    title = " ".join(_clean(job.title))
    return f"{title}|{_old_company(job.company_name)}|{_old_location(job.location)}"


def _new_key(job: Any) -> str:
    title, company = _new_title(job.title), _new_company(job.company_name)
    return f"{title}|{company}|{_new_location(job.location)}"


def _move_applications(moves: dict[int, str]) -> None:
    """Set the key by row id where the unique constraint has room for it.

    One row may need the key another is about to give up, so this repeats until
    nothing more can move.
    """
    bind = op.get_bind()
    rows = bind.execute(sa.select(_application).order_by(_application.c.id)).all()
    taken = {(row.cv_profile_id, row.job_dedup_key) for row in rows}
    waiting = [
        row for row in rows if moves.get(row.id, row.job_dedup_key) != row.job_dedup_key
    ]
    moved = True
    while moved:
        moved = False
        for row in list(waiting):
            target = (row.cv_profile_id, moves[row.id])
            if row.cv_profile_id is not None and target in taken:
                continue
            bind.execute(
                _application.update()
                .where(_application.c.id == row.id)
                .values(job_dedup_key=target[1])
            )
            taken.discard((row.cv_profile_id, row.job_dedup_key))
            taken.add(target)
            waiting.remove(row)
            moved = True


def _rekey(
    old_key: Callable[[Any], str],
    new_key: Callable[[Any], str],
    old_company: Callable[[str], str],
    new_company: Callable[[str], str],
) -> None:
    if op.get_context().as_sql:
        raise RuntimeError("This data migration needs a live database connection.")
    bind = op.get_bind()
    for company in bind.execute(sa.select(_company)).all():
        name = new_company(company.name)
        if company.normalized_name == old_company(company.name) != name:
            bind.execute(
                _company.update()
                .where(_company.c.id == company.id)
                .values(normalized_name=name)
            )

    keys: dict[int, tuple[str, str]] = {}
    for job in bind.execute(sa.select(_job)).all():
        old, new = keys[job.id] = old_key(job), new_key(job)
        if job.dedup_key != new:
            bind.execute(_job.update().where(_job.c.id == job.id).values(dedup_key=new))
        if job.source == "manual" and job.source_id == old:
            bind.execute(
                _job.update().where(_job.c.id == job.id).values(source_id=None)
            )

    applications = bind.execute(sa.select(_application)).all()
    _move_applications(
        {
            application.id: keys[application.job_id][1]
            for application in applications
            if application.job_id in keys
            and application.job_dedup_key == keys[application.job_id][0]
        }
    )


def upgrade() -> None:
    _rekey(_old_key, _new_key, _old_company, _new_company)


def downgrade() -> None:
    _rekey(_new_key, _old_key, _new_company, _old_company)
