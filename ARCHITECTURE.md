# Architecture

How CareerAgent is put together and which rules each part must keep. The
[decision records](docs/adr/) explain why; the code is the reference for exact
signatures.

## Overview

A Streamlit app (`app.py`) calls Python services in `core/`. Everything runs in
one local process for one person. Data lives in a SQLite file and a folder of
encrypted files. AI is optional.

```mermaid
flowchart TB
    subgraph Screens
        UI[app.py]
    end
    subgraph Services["core/"]
        Facade[facade.py]
        Jobs[ingestion, fetching,<br>enrichment]
        Match[matching]
        Resume[resume]
        Track[tracking, alerting,<br>analytics]
        Out[outreach]
        Direct[cv_parser, job_finder,<br>contact_finder, personalization,<br>validators, whatsapp]
        LLM[llm.py]
    end
    subgraph Data
        DB[(Database<br>core/db)]
        Files[(Encrypted files<br>storage.py, workspace.py)]
    end
    subgraph Outside["Outside this computer"]
        Boards[Public job APIs]
        Search[DuckDuckGo]
        Groq[Groq]
        Gmail[Gmail drafts]
    end
    Ollama[Ollama, local]
    Ext[Browser extension]

    UI --> Facade
    UI --> Direct
    Facade --> Jobs & Match & Resume & Track & Out
    Facade --> DB & Files
    UI --> Files
    Jobs --> Boards
    Direct --> Search
    Direct --> LLM
    Resume --> LLM
    LLM --> Ollama
    LLM -.->|only if chosen| Groq
    Out --> Gmail
    UI -.->|exported file| Ext
```

`core/facade.py` is the intended entry point: it opens the database session and
returns plain values. `app.py` still calls the modules in the "direct" box
itself. [#12](https://github.com/aaron-seq/CareerAgent/issues/12) tracks moving
those behind the facade; new features should start there.

## What each part does

| Path | Responsibility |
| --- | --- |
| `app.py` | Six screens and their session state |
| `core/facade.py` | One function per user action; database sessions; plain return values |
| `core/models.py`, `core/candidate.py` | Pydantic models for CVs, jobs, contacts and drafts; the answers a CV cannot give |
| `core/cv_parser.py` | CV text or PDF to a structured profile through a model; recovers the real links in a PDF |
| `core/resume/` | CV builder, readiness checks, truthful tailoring, cover letters, PDF, Markdown, JSON and LaTeX output |
| `core/ingestion/` | One adapter per job source; see [job sources](docs/JOB_SOURCES.md) |
| `core/fetching/` | Recognizes careers pages, reads JSON-LD, and fetches politely (robots.txt, rate limit) |
| `core/normalize.py`, `core/matching/` | Job identity, duplicate detection, embeddings and explained scores |
| `core/enrichment/` | Salary, visa sponsors, likely stale postings and filters |
| `core/tracking.py`, `core/analytics.py`, `core/alerting/` | Application status and reminders; funnel and interview questions; digest |
| `core/contact_finder.py`, `core/personalization.py`, `core/validators.py` | Contact search, message drafts and draft checks |
| `core/outreach/`, `core/gmail_drafts.py` | Checks before any Gmail draft, then creates it. Nothing sends mail. |
| `core/apply.py` | Application links and the file the extension imports |
| `core/llm.py`, `core/prompts.py` | Ollama and Groq clients with the same interface; prompts that ask for JSON |
| `core/db/` | Tables, encrypted columns, queries and automatic SQLite upgrades |
| `core/storage.py`, `core/workspace.py`, `core/atomic.py` | Encrypted files, session recovery, and writes that finish or change nothing |
| `extension/` | Manifest V3 autofill for Greenhouse, Lever and Ashby; see its [reference](extension/README.md) |

## From a CV to an application

```mermaid
sequenceDiagram
    actor You
    participant App as app.py
    participant Core as core services
    participant DB as Database
    You->>App: Build or import a CV
    App->>Core: Validate
    Core->>DB: Save encrypted
    You->>App: Import jobs
    App->>Core: Fetch from the source
    Core->>DB: Add new jobs, update known ones
    You->>App: Re-score matches
    Core->>DB: Mark duplicates, enrich, score
    DB-->>App: Ranked jobs with matched and missing skills
    You->>App: Prepare an application
    Core-->>App: Reordered CV, optional drafts
    You->>App: Download files and record the application
```

## Rules the code must keep

**Never invent.** Tailoring reorders skills and complete experience records; a
guard rejects any other change. Cover letters are checked for numbers and
employers that the CV does not contain; emails and messages only for length and
form. These checks are heuristics, so a person must still read every draft
([#43](https://github.com/aaron-seq/CareerAgent/issues/43)).

**Unknown is not "no".** Sponsorship, relocation, layoffs and similar facts have
three states. A missing value is never shown or exported as a negative.

**A person submits.** The extension fills a field only when its label, type and
section agree on the meaning, marks what it left blank and never submits.
Voluntary demographic answers are exported only with saved consent, and the
extension drops them without it.

**A score names its inputs.** Each saved score records the CV, the job content
and the scoring version it came from. If any of them changed, the score is
withheld until the next refresh.

**Local first.** Ollama is the default. Groq receives prompts, which can include
CV text, only after the person selects it in that session
([ADR 0005](docs/adr/0005-cloud-llm-provider-for-pii-work.md)).

**Official sources first.** Imports use public APIs and JSON-LD. Page scraping is
a labeled fallback that honors robots.txt.

**Outreach is gated.** Creating a Gmail draft rechecks the recipient, opt-outs,
sender identity, postal address, assessment note and daily limit for the exact
text. Concurrent checks are serialized; only the SQLite path is tested.

**Writes are complete or absent.** Local files are written beside the target and
swapped in. Database upgrades run in one transaction after a backup.

## Storage and keys

| What | Where | Encrypted |
| --- | --- | --- |
| CVs, application answers, contact email and phone, draft bodies | Database | Yes |
| Names, links, subjects, notes, job data | Database | No ([#42](https://github.com/aaron-seq/CareerAgent/issues/42)) |
| Saved drafts, CV copies, session recovery | `careeragent_data/` | Yes |
| ZIP exports and downloads | `careeragent_data/exports/` and where you save them | No |

The key is `CAREERAGENT_ENCRYPTION_KEY`, or a private file created on first use.
[Operations](docs/OPERATIONS.md) covers backups and upgrades, and
[SECURITY.md](SECURITY.md) lists what is not protected. SQLite is the supported
database. Postgres works through Alembic but has no integration tests.
