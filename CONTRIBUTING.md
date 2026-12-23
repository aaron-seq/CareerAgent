# Contributing to CareerAgent

Bug reports, documentation fixes, synthetic test data and code are all welcome.
By taking part you agree to the [code of conduct](CODE_OF_CONDUCT.md). Report
security problems [privately](SECURITY.md).

## Pick something to work on

- [Good first issues](https://github.com/aaron-seq/CareerAgent/issues?q=is%3Aissue%20state%3Aopen%20label%3A%22good%20first%20issue%22)
  name the files, the expected result and how to check it.
- Comment on an issue before starting something large, so two people do not
  build the same thing.
- The [roadmap](ROADMAP.md) lists what is out of scope. Automatic submission,
  logged-in scraping and invented experience will not be accepted.

## Development setup

You need Git, Python 3.11 (3.11.5 or newer), 3.12 or 3.13, and Node.js for the extension tests.
Fork the repository, clone your fork, then run:

```bash
python3 -m scripts.setup
source .venv/bin/activate   # PowerShell: .venv\Scripts\Activate.ps1
python -m scripts.check
```

Setup creates `.venv` and, on Linux x86-64, installs the reviewed
[lock](requirements/locks/README.md). Other platforms resolve
`requirements-test.txt`, so their versions can differ from CI. Tests need no
model, API key or account. Copy `.env.example` to `.env` only to try an optional
integration by hand.

## Changes and checks

Link an existing issue or open one describing the problem and how you would know
it is fixed. Very small fixes need no issue. Use a dedicated `feature/`, `fix/`,
`docs/`, `refactor/` or `test/` branch; keep unrelated work separate. Follow [repository conventions](CLAUDE.md)
and the [component contracts](ARCHITECTURE.md).

```bash
python -m scripts.check             # lint, format, mypy, Python coverage, Node
python -m scripts.check lint test   # selected checks while developing
python -m scripts.check docker      # build, actual screens, persistence, health
```

The full default command is required before submitting a change. CI exercises
Linux Python 3.11-3.13 and Docker; a local result covers its actual environment.
For a trusted TLS proxy, Docker accepts
`--docker-ca-bundle /path/to/trusted.pem`; keep certificate verification on.

Add meaningful pytest regression tests in `tests/test_*.py` for changed
behavior. Mock external APIs, including Ollama, job boards and Gmail. The
extension has separate tests in `extension/test/`, run with `node --test`
from `extension/`. Do not weaken assertions or skip checks to get a green run.

Exercise affected screens with synthetic data. For parsing/export changes,
check real PDF hyperlinks, selectable text and grounded claims. For workflow
changes, check navigation, refresh, per-CV/job state and failed writes. For
provider changes, state whether the boundary was mocked or actually exercised.
Do not send messages or submit employer applications as routine verification.

## Code and privacy

Ruff formats Python to 88 columns; mypy checks all repository Python files.
Keep functions focused, document public contracts and use Pydantic v2 models.
Put business rules in `core/` services rather than new UI paths. Log actionable
failures without model responses, CV content or credentials. Preserve theme,
offline-font, encryption and human-review rules in [CLAUDE.md](CLAUDE.md).

Do not commit local data, credentials, keys or raw sensitive logs. Review
explicitly selected paths with `git diff --cached` before committing; avoid
staging an entire workspace blindly. Preserve licenses, migrations and useful
validation evidence.

## Pull requests

Use conventional commits (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`,
`chore:`). Explain the concrete problem and resulting behavior in the PR;
include the issue, actual checks and environment, unrun checks, compatibility
and rollback where material. Add screenshots for visible changes. Distinguish
self/agent review from independent human review.

Update the guide your change affects and add a line under **Unreleased** in the
[changelog](CHANGELOG.md). Maintainers keep [status](PROGRESS.md) current. Add an
[ADR](docs/adr/) only for a consequential architectural decision, and say plainly
which external integrations you did not exercise.

## Releases

A maintainer moves **Unreleased** to a version in the changelog and pushes a
`vX.Y.Z` tag. The release workflow then prepares a draft for a person to review
and publish. Issues labeled `needs-info` close after 75 days without a reply;
nothing else closes automatically.
