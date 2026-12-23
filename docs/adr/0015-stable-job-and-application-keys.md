# ADR 0015: What makes two jobs the same

Date: 2026-12-23

Status: Accepted

## Context

A stored key of title, company and location decides whether an application
already exists for a job, and helps to find duplicate postings. The key dropped
the region of remote jobs, all but two words of other locations, everything
outside the Latin alphabet, and the signs in "C++" and "C#". Different jobs were
hidden or overwrote each other, and a second application was refused.

## Decision

- The key keeps the whole title, company and location.
- Two postings are shown as one only when company and full location agree and
  every word of the title matches, apart from order and small spelling
  differences. An unknown location matches only another unknown one. Hiding a
  real vacancy costs its apply link; showing a duplicate costs a glance.
- A job pasted without a link has no id. The app compares its full title and
  location with the saved ones instead.
- Migration `8e41b7c03f9a` recomputes the keys and moves each application with
  its job. An application whose job is gone, or whose new key is taken, keeps the
  key it has. No row is removed.

## Consequences

- "Austin, TX" and "Austin, TX, USA" have different keys. The job is still listed
  once, but a saved copy with the other spelling can get its own application.
  A city named in two languages, such as Munich and München, is listed twice.
- Two openings with the same title in the same place still count as one job
  ([#75](https://github.com/aaron-seq/CareerAgent/issues/75)).
- Any later change to these keys needs a migration that recomputes them, so the
  functions in `core/normalize.py` carry a warning.

## Rollback

`alembic downgrade 5d2f8a4c7b16` restores the older keys. Where one CV applied to
several places for one role, only one application gets the older key back. Jobs
pasted without a link keep no id.
