# ADR 0015: What makes two jobs the same

Date: 2026-12-23

Status: Accepted

## Context

A stored key of title, company and location decides two things: which imported
postings are hidden as duplicates, and whether an application already exists for
a job. The key dropped the region of remote jobs, everything outside the Latin
alphabet, and the signs in "C++" and "C#". Different jobs were hidden, and a
second application was refused.

## Decision

- Hiding a job as a duplicate needs full locations that agree. An unknown
  location matches only another unknown one. Hiding a real vacancy costs its
  apply link; showing a duplicate costs a glance.
- The key keeps the region of a remote job, text in other scripts, and "C++" and
  "C#". It still shortens on-site locations, because boards write one city in
  many ways.
- Keys of ordinary Latin titles, names and places do not change. Migration
  `8e41b7c03f9a` recomputes the others and moves applications with their job.
- A row whose region cannot be known, or whose new key is taken, keeps the key it
  has. No row is removed.

## Consequences

Two on-site cities that share a name, such as San Jose in California and in Costa
Rica, still count as one place for applications
([#75](https://github.com/aaron-seq/CareerAgent/issues/75)). Any later change to
these keys needs a migration that recomputes them, so the functions in
`core/normalize.py` carry a warning.

## Rollback

`alembic downgrade 5d2f8a4c7b16` restores the older keys. Where one CV applied to
several regions of a role, only one application gets the older key back.
