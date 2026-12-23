# ADR 0014: Upgrade SQLite databases when the app starts

Date: 2026-12-23

Status: Accepted

## Context

The app created its tables directly and never recorded an Alembic revision.
`alembic upgrade head`, the documented upgrade, therefore failed on every
database the app itself had made ("table company already exists"), and no later
migration could reach a user. The owner of a local file should not have to know
what a migration is.

## Decision

- `init_db` creates a SQLite file at the current revision or upgrades it to that
  revision. The check runs once per process and engine.
- For a file without a recorded revision, compare its real columns with what
  each migration produces and use the oldest match. Repeating a migration that
  leaves the columns unchanged is safe; skipping one is not.
- Upgrade in a single transaction that holds the write lock, after writing a
  private copy of a populated file with SQLite's backup API.
- Refuse a schema that no release produced, or one from a newer release, without
  changing it, and explain what to do.
- Leave Postgres to its operator. `alembic upgrade head` also works on SQLite
  files made by the app and reads `DATABASE_URL` the way the app does.

## Consequences

People upgrade by updating the code and starting the app. Backup copies hold the
same personal data as the original and stay until the person deletes them, so
the operations guide says so. A migration must now be safe to run unattended on
real user data, and each one needs a test from the previous schema.

## Rollback

Restore the backup copy and the previous code together. Older code cannot open a
database that a newer version upgraded; it does not detect this, so never point
it at the upgraded file.
