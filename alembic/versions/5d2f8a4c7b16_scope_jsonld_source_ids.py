"""scope JSON-LD posting ids by site and employer; drop stringified "None" ids

Revision ID: 5d2f8a4c7b16
Revises: 3c90c531157f
Create Date: 2026-12-23 10:00:00

Data only. Postings read from a page's JSON-LD were stored under the employer's
bare identifier, so two employers using the same number shared one row. The id
now starts with the site and the employer; stored rows get the same form, from
their own URL and company, so importing an unchanged page updates its row.

An adapter that found no id stored the text "None". Those rows become NULL and
are matched by content from now on.

A row that another employer's posting already replaced cannot be recovered: it
keeps the content it has now, and gets the id belonging to that content. A row
whose new id another row already has keeps the id it has.

Downgrade restores the bare identifier unless another row has it. Rows set to
NULL stay NULL.
"""

import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

import sqlalchemy as sa

from alembic import op

revision: str = "5d2f8a4c7b16"
down_revision: str | None = "3c90c531157f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_job = sa.table(
    "job_posting",
    sa.column("id", sa.Integer),
    sa.column("source", sa.String),
    sa.column("source_id", sa.String),
    sa.column("company_name", sa.String),
    sa.column("url", sa.String),
)

# Frozen copies: a migration must not change when application code does.
_COMPANY_SUFFIXES = set(
    "inc incorporated llc ltd limited corp corporation co gmbh plc sa ag bv the".split()
)


def _scope(url: str | None, company: str) -> str:
    try:
        host = urlsplit(url or "").hostname or ""
    except ValueError:
        host = ""
    words = re.sub(r"[^a-z0-9 ]+", " ", company.lower()).split()
    employer = " ".join(word for word in words if word not in _COMPANY_SUFFIXES)
    return f"{host.removeprefix('www.')}|{employer or company.casefold().strip()}|"


def _rows() -> Sequence[Any]:
    if op.get_context().as_sql:
        raise RuntimeError("This data migration needs a live database connection.")
    return (
        op.get_bind()
        .execute(sa.select(_job).where(_job.c.source_id.is_not(None)))
        .all()
    )


def _store(row_id: int, source_id: str | None) -> None:
    op.get_bind().execute(
        _job.update().where(_job.c.id == row_id).values(source_id=source_id)
    )


def upgrade() -> None:
    rows = _rows()
    taken = {row.source_id for row in rows if row.source == "jsonld"}
    for row in rows:
        if row.source_id == "None":
            _store(row.id, None)
        elif row.source == "jsonld":
            scope = _scope(row.url, row.company_name)
            scoped = scope + row.source_id
            if not row.source_id.startswith(scope) and scoped not in taken:
                _store(row.id, scoped)
                taken.add(scoped)


def downgrade() -> None:
    rows = [row for row in _rows() if row.source == "jsonld"]
    taken = {row.source_id for row in rows}
    for row in rows:
        bare = row.source_id.removeprefix(_scope(row.url, row.company_name))
        if bare not in taken:
            _store(row.id, bare)
            taken.add(bare)
