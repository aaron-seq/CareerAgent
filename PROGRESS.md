# Project status

Checkpoint: 2026-12-23. This page says what was checked and what to do next.
The [changelog](CHANGELOG.md) lists what changed, the [roadmap](ROADMAP.md) says
why, and issues hold the acceptance criteria.

## State

- The fixes, cleanup and contributor files listed under **Unreleased** were merged
  into `main` with
  [#122](https://github.com/aaron-seq/CareerAgent/pull/122).
- The dependency audit fails on `main`, so GitHub skips the container check.
- There is no tagged release and no hosted version.

## Checked

| Check | Result |
| --- | --- |
| Python tests on 3.11, 3.12 and 3.13 | 1,680 passed on each, without network access |
| Extension tests | 101 passed |
| Lint, format and types | Passed |
| Container build and smoke test | Passed on a local machine |
| SQLite and Postgres 16 upgrades from the schema before #122 | Passed on a local machine, with sample data |
| Strict dependency audit | Fails on one Pillow advisory that has no fixed release |

The other rows also ran on GitHub after the merge. Everything ran on Linux with
invented data and mocked services. Agents wrote and reviewed the changes; no
independent human review is recorded.

Not checked: Windows and macOS, a live Ashby form
([#13](https://github.com/aaron-seq/CareerAgent/issues/13)), a real Gmail account
([#14](https://github.com/aaron-seq/CareerAgent/issues/14)), live job sources and
AI providers, and GitHub Codespaces.

## Waiting for the owner

- **Personal data in Git history**
  ([#38](https://github.com/aaron-seq/CareerAgent/issues/38)): decide whether to
  rewrite history. Every existing clone and fork would have to be replaced.
- **Pillow advisory**
  ([#119](https://github.com/aaron-seq/CareerAgent/issues/119)): wait for a
  fixed release, which keeps the audit red, or record a dated exception.
- **Repository settings:** secret scanning, Dependabot alerts and private
  vulnerability reporting need an administrator.

## Next

1. Decide the Pillow and Git history questions above.
2. Finish the
   [First release milestone](https://github.com/aaron-seq/CareerAgent/milestone/4)
   and tag the first version.
3. Take the first item under **Next** in the [roadmap](ROADMAP.md).

Earlier checkpoints are in
[Git history](https://github.com/aaron-seq/CareerAgent/commits/main/PROGRESS.md).
