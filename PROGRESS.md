# Project status

Checkpoint: 2026-12-23. This page says what was checked and what to do next.
The [changelog](CHANGELOG.md) lists what changed, the [roadmap](ROADMAP.md) says
why, and issues hold the acceptance criteria.

## State

- `main` is at
  [`e461aae`](https://github.com/aaron-seq/CareerAgent/commit/e461aaeac996237040d2308149daa314e18d2466).
  Its dependency audit fails, so its container check does not run.
- Branch `claude/bold-dirac-1sw4e9` holds the fixes, cleanup and contributor
  files listed under **Unreleased**. It waits for a person to review and merge it.
- There is no tagged release and no hosted version.

## Checked on the branch

| Check | Result |
| --- | --- |
| Python tests on 3.11, 3.12 and 3.13 | 1,680 passed on each, without network access |
| Extension tests | 101 passed |
| Lint, format and types | Passed |
| Container build and smoke test | Passed |
| SQLite and Postgres 16 upgrades from the `main` schema | Passed, with sample data |
| Strict dependency audit | Fails on one Pillow advisory that has no fixed release |

These ran on Linux with invented data and mocked services. Agents wrote and
reviewed the changes; no independent person has reviewed them yet.

Not checked: Windows and macOS, a live Ashby form
([#13](https://github.com/aaron-seq/CareerAgent/issues/13)), a real Gmail account
([#14](https://github.com/aaron-seq/CareerAgent/issues/14)), live job sources and
AI providers, and GitHub Codespaces.

## Waiting for the owner

- **Personal data in Git history**
  ([#38](https://github.com/aaron-seq/CareerAgent/issues/38)): decide whether to
  rewrite history. Every existing clone and fork would have to be replaced.
- **Pillow advisory:** wait for a fixed release, which keeps the audit red, or
  record a dated exception.
- **Repository settings:** secret scanning, Dependabot alerts and private
  vulnerability reporting need an administrator.

## Next

1. Review and merge the branch, then tag the first release.
2. Take the first item under **Next** in the [roadmap](ROADMAP.md).

Earlier checkpoints are in
[Git history](https://github.com/aaron-seq/CareerAgent/commits/main/PROGRESS.md).
