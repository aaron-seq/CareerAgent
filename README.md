<a id="top"></a>

<div align="center">

# CareerAgent

**Find jobs, tailor your CV and track applications from your own computer.<br>
Tailoring never adds experience, and only you press submit.**

[![CI](https://github.com/aaron-seq/CareerAgent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/aaron-seq/CareerAgent/actions/workflows/ci.yml)
[![Python 3.11 to 3.13](https://img.shields.io/badge/python-3.11%20to%203.13-3776AB?logo=python&logoColor=white)](#quick-start)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Contributions welcome](https://img.shields.io/badge/contributions-welcome-orange)](CONTRIBUTING.md)

[Quick start](#quick-start) ·
[Your first application](#your-first-application) ·
[Compare](#how-it-compares) ·
[Troubleshooting](#troubleshooting) ·
[Docs](docs/README.md) ·
[Roadmap](ROADMAP.md)

<img src="docs/images/pipeline.png" width="820" alt="Pipeline screen listing scored jobs with matched and missing skills, using invented sample data">

</div>

<details>
<summary><b>Contents</b></summary>

- [What it does](#what-it-does)
- [Quick start](#quick-start)
- [Your first application](#your-first-application)
- [How it works](#how-it-works)
- [How it compares](#how-it-compares)
- [Privacy](#privacy)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Contributing](#contributing)

</details>

<a id="features"></a>

## What it does

| Step | What you get | Needs AI? |
| --- | --- | --- |
| **Find** | Jobs from six company-board systems and seven job feeds, a careers-page URL, or pasted text. Imported jobs keep their source link. | No |
| **Match** | A score for each job, with the skills your CV covers and the ones it does not. | No |
| **Prepare** | A CV builder with PDF, Markdown, JSON and Overleaf export. Tailoring only reorders what you wrote. | No |
| **Write** | Drafts of cover letters and emails for you to check. | Yes, local or cloud |
| **Apply** | A browser extension that fills Greenhouse, Lever and Ashby forms and leaves unclear questions blank. | No |
| **Track** | Status, notes and follow-up reminders for every application. | No |

<p align="right"><a href="#top">Back to top</a></p>

<a id="getting-started"></a>
<a id="prerequisites"></a>
<a id="installation"></a>

## Quick start

You need Git and Python 3.11 (3.11.5 or newer), 3.12 or 3.13.

**1. Get the code**

```bash
git clone https://github.com/aaron-seq/CareerAgent.git
cd CareerAgent
```

**2. Install** into a private `.venv` folder

```bash
python3 -m scripts.setup --runtime
```

**3. Start the app**, then open the address it prints, usually <http://localhost:8501>

```bash
.venv/bin/streamlit run app.py
```

On Windows, use `py -3.12 -m scripts.setup --runtime` and then
`.venv\Scripts\streamlit run app.py`.

> [!TIP]
> Nothing else is required: no account, API key or AI model. To add AI writing,
> see [connect a model](docs/USAGE.md#connect-an-ai-model).

<a id="docker"></a>
<a id="deployment"></a>

<details>
<summary><b>Other ways to run it</b></summary>

**Docker**, with a local Ollama service beside it:

```bash
docker compose up -d --build
```

[Docker notes](docs/OPERATIONS.md#docker) cover the model download, backups and
data volumes.

**A cloud development environment** for contributors, using invented data only
because it runs on GitHub's servers:

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/aaron-seq/CareerAgent)

</details>

<p align="right"><a href="#top">Back to top</a></p>

<a id="build-a-cv-and-improve-its-readiness"></a>
<a id="save-application-answers-and-prepare-autofill"></a>

## Your first application

1. **Onboarding:** build a CV from your own facts, or import a PDF if a model is
   connected.
2. **Job Discovery:** paste a company careers URL, search a job feed, or paste a
   description.
3. **Pipeline:** compare scores, then choose **Prepare application**. Each job
   keeps its own drafts.
4. Check every claim, download your materials, and apply on the employer's site.
   The [extension](extension/README.md) can fill the form. You submit it.
5. Record the status, and CareerAgent reminds you to follow up.

The [usage guide](docs/USAGE.md) covers each step in detail.

<a id="technical-architecture"></a>
<a id="platform-architecture-v2-api-first"></a>

## How it works

```mermaid
flowchart LR
    You([You]) --> UI[Streamlit app]
    UI --> Core[Python services<br>import, match, tailor, track]
    Core <--> Data[(Local database<br>and encrypted files)]
    Core -->|public job APIs| Jobs[Job boards]
    Core -.->|optional| Local[Ollama<br>on your computer]
    Core -.->|optional, your choice| Cloud[Groq<br>cloud model]
    UI -->|you export a file| Ext[Browser extension]
    Ext -->|fills fields| Form[Application form]
    You -->|review and submit| Form
```

<details>
<summary><b>What happens when you apply</b></summary>

```mermaid
sequenceDiagram
    actor You
    participant App as CareerAgent
    participant Ext as Extension
    participant Form as Employer form
    You->>App: Choose a job and prepare it
    App-->>You: Reordered CV and what it does not cover
    You->>App: Review answers and download the autofill file
    You->>Ext: Import the file
    You->>Ext: Choose Autofill this page
    Ext->>Form: Fill fields it understands
    Ext-->>You: Mark unclear questions in amber
    You->>Form: Check everything and submit
    You->>App: Record the application
```

</details>

<a id="project-structure"></a>

<details>
<summary><b>Project map</b></summary>

```text
app.py            Streamlit screens
core/             Business logic
  facade.py         Entry point the screens use
  ingestion/        Job board adapters
  matching/         Duplicate detection and scoring
  resume/           CV builder, tailoring, PDF and LaTeX
  outreach/         Checks before any email draft
  db/               Tables, encryption and queries
extension/        Browser extension (Manifest V3) and its tests
alembic/          Database migrations
scripts/          Setup, checks, digest and dataset tools
tests/            Python tests
docs/             Guides and decision records
```

</details>

[Architecture](ARCHITECTURE.md) explains the components, and the
[decision records](docs/adr/) explain why they are built this way.

<p align="right"><a href="#top">Back to top</a></p>

## How it compares

Each project solves a different problem. This table follows each README as of
2026-12-23, and licenses as GitHub or the README shows them. "Not stated" means
the README does not say.

| | CareerAgent | [AIHawk](https://github.com/feder-cr/Jobs_Applier_AI_Agent) | [JobSync](https://github.com/Gsync/jobsync) | [JobOps](https://github.com/DaKheera47/job-ops) | [Resume Matcher](https://github.com/srbhr/Resume-Matcher) |
| --- | --- | --- | --- | --- | --- |
| **Best for** | Reviewed applications on one computer | Applying to many jobs automatically | A self-hosted tracker | Searching many boards and tracking | Tailoring a CV |
| **Who submits** | You | The app, after you approve a list | Not stated | You | Not stated |
| **Fills forms** | Yes, three systems | Yes | Not stated | Not stated | Not stated |
| **Finds jobs** | 13 sources with public APIs | 38 public sources | Greenhouse, Lever, Ashby | 10+ boards, including LinkedIn and Indeed | You paste the job |
| **Tracks applications** | Yes | Keeps a record of each one | Yes | Yes, updated from Gmail | Not stated |
| **Local model** | Yes, optional | Not stated | Yes | Yes | Yes |
| **Usable without AI** | Yes, except writing, CV import, web search and pasted job links | Not stated | Not stated | Not stated | Scoring only |
| **License** | MIT | MIT | MIT | AGPLv3 with Commons Clause | Apache-2.0 |

Choose another tool if you want automatic applications, LinkedIn or Indeed
search, a hosted service, or status updates read from your inbox. CareerAgent
does none of these.

<p align="right"><a href="#top">Back to top</a></p>

<a id="ethics-guardrails-enforced-in-code"></a>
<a id="existing-local-artifacts"></a>
<a id="refresh-safely"></a>
<a id="outreach-limits"></a>

## Privacy

- Your CV, contacts and drafts are encrypted in local storage. Some labels and
  notes in the database are not; [SECURITY.md](SECURITY.md) lists them.
- Job searches go to the boards you query. CV text goes to an AI service only if
  you connect the cloud model, and the app says so when you choose it.
- Files you export are readable by anyone who has them.

> [!IMPORTANT]
> Back up `.careeragent_key`, `careeragent.db` and `careeragent_data/`
> **together**. Without the matching key, encrypted data cannot be recovered.

<a id="upgrading-from-python-39-or-310"></a>

## Troubleshooting

| Problem | What to do |
| --- | --- |
| `CareerAgent needs Python 3.11.5 or newer` | Run setup with a supported version, for example `python3.12 -m scripts.setup --runtime`. |
| `ensurepip is not available` (Ubuntu or Debian) | Run the `apt install` command from the message with `sudo` in front, then run setup again. |
| `.venv uses Python …` | The folder belongs to another Python version. Rename or remove `.venv`, then run setup again. |
| Another program or page opens at port 8501 | CareerAgent took the next free port. Open the address shown in the terminal. |
| **Connect AI** says the model is unavailable | Start Ollama and run `ollama pull llama3.1:8b`, or choose a model you already have. |
| The cloud model reports a rate limit | Wait for the quota to reset, or use a local model for long CVs. |
| A saved CV cannot be opened | The key does not match the data. Restore the original `.careeragent_key`; do not create a new one. |
| The database needs an upgrade | See [upgrading](docs/OPERATIONS.md#upgrading). |

Still stuck? [Open a bug report](https://github.com/aaron-seq/CareerAgent/issues/new/choose)
using invented data.

## Known limitations

- One person on one computer. There is no login, so do not put it on a public server.
- Scores compare text and known skills. They are not an ATS score or a hiring
  prediction, and coverage outside software roles is weaker.
- Autofill has not been checked on a live Ashby form
  ([#13](https://github.com/aaron-seq/CareerAgent/issues/13)), and Gmail drafts
  have not been checked with a live account
  ([#14](https://github.com/aaron-seq/CareerAgent/issues/14)).
- PDF export covers Latin, Greek and Cyrillic scripts. Markdown and JSON keep
  any text.
- LinkedIn, Indeed, Wellfound and similar sites are
  [not imported](docs/JOB_SOURCES.md#not-supported-on-purpose). Paste the
  description instead.

<a id="running-the-platform-pieces"></a>

## Contributing

Small fixes are welcome, including in documentation and synthetic test data.
[Good first issues](https://github.com/aaron-seq/CareerAgent/issues?q=is%3Aissue%20state%3Aopen%20label%3A%22good%20first%20issue%22)
name the files to change and how to check them.

```bash
python3 -m scripts.setup             # adds the test and lint tools
source .venv/bin/activate
python -m scripts.check              # the same checks as CI, except audit and Docker
```

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. The
[code of conduct](CODE_OF_CONDUCT.md) applies everywhere in the project.

Thank you to [everyone who has contributed](https://github.com/aaron-seq/CareerAgent/graphs/contributors).

## License

[MIT](LICENSE). Bundled fonts keep [their own license](assets/fonts/LICENSE.txt).
