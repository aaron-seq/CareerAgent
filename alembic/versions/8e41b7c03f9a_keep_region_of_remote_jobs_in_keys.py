"""keep the region of a remote job in its key, and move applications along

Revision ID: 8e41b7c03f9a
Revises: 5d2f8a4c7b16
Create Date: 2026-12-23 12:00:00

Data only. Every remote location used to become "remote" in the job key, so an
application to a US role counted as one to the UK role of the same title. Keys
are computed again from each job's own title, company and location.

The key is copied into applications, and it is the source id of jobs pasted
without a URL. Both follow the job they belong to. These keep what they have:

- an application whose job is gone, or that was made under another title,
  company or location than its job has now: its region cannot be known;
- a row whose new value another row already has (only possible when two spellings
  of plain "remote", such as "Worldwide", become equal).

Downgrade computes the older keys the same way. One CV may by then have
applications to several regions of a role, and the older key allows only one:
the others keep the newer key, which older code does not recognize as a
duplicate. No row is removed in either direction.
"""

import re
import unicodedata
from typing import Any, Callable, Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "8e41b7c03f9a"
down_revision: Union[str, None] = "5d2f8a4c7b16"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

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
    text = _fold(_REMOTE_IN.sub(r"\1 ", (location or "").casefold()))
    for pattern, name in _REGION_ALIASES:
        text = re.sub(pattern, name, text)
    text, remote = _REMOTE.subn(" ", text)
    if not remote:
        return " ".join(_clean(location)[:2])
    return " ".join(["remote", *sorted(set(text.split()) - _NOT_A_REGION)])


def _key(job: Any, place: Callable[[str | None], str]) -> str:
    company = [w for w in _clean(job.company_name) if w not in _COMPANY_SUFFIXES]
    return "|".join(
        [" ".join(_clean(job.title)), " ".join(company), place(job.location)]
    )


def _move(table: Any, column: str, unique_with: str, moves: dict[int, str]) -> None:
    """Set ``column`` by row id where the unique constraint has room for it.

    One row may need the value another is about to give up, so this repeats until
    nothing more can move.
    """
    bind = op.get_bind()
    rows = bind.execute(
        sa.select(
            table.c.id,
            table.c[unique_with].label("scope"),
            table.c[column].label("value"),
        ).order_by(table.c.id)
    ).all()
    taken = {(row.scope, row.value) for row in rows}
    waiting = [row for row in rows if moves.get(row.id, row.value) != row.value]
    moved = True
    while moved:
        moved = False
        for row in list(waiting):
            target = (row.scope, moves[row.id])
            if row.scope is not None and target in taken:
                continue
            bind.execute(
                table.update().where(table.c.id == row.id).values({column: target[1]})
            )
            taken.discard((row.scope, row.value))
            taken.add(target)
            waiting.remove(row)
            moved = True


def _rekey(
    before: Callable[[str | None], str], after: Callable[[str | None], str]
) -> None:
    if op.get_context().as_sql:
        raise RuntimeError("This data migration needs a live database connection.")
    bind = op.get_bind()
    keys: dict[int, tuple[str, str]] = {}
    source_ids: dict[int, str] = {}
    for job in bind.execute(sa.select(_job)).all():
        old, new = keys[job.id] = _key(job, before), _key(job, after)
        if job.dedup_key != new:
            bind.execute(_job.update().where(_job.c.id == job.id).values(dedup_key=new))
        if job.source == "manual" and job.source_id == old:
            source_ids[job.id] = new
    _move(_job, "source_id", "source", source_ids)

    applications = bind.execute(sa.select(_application)).all()
    _move(
        _application,
        "job_dedup_key",
        "cv_profile_id",
        {
            application.id: keys[application.job_id][1]
            for application in applications
            if application.job_id in keys
            and application.job_dedup_key == keys[application.job_id][0]
        },
    )


def upgrade() -> None:
    _rekey(_old_location, _new_location)


def downgrade() -> None:
    _rekey(_new_location, _old_location)
