# Using CareerAgent

[Overview](../README.md) | [Operations and recovery](OPERATIONS.md) | [Job sources](JOB_SOURCES.md) | [Extension reference](../extension/README.md)

## Connect an AI model

You need a model only to import a PDF or text CV, write drafts, search the web
for jobs or contacts, and use **Paste Job URL**. Everything else works without one.

| | Local (Ollama) | Cloud (Groq) |
| --- | --- | --- |
| Where your CV text goes | Stays on your computer | Sent to Groq |
| Setup | Install [Ollama](https://ollama.com), then run `ollama pull llama3.1:8b` | Copy `.env.example` to `.env` and set `GROQ_API_KEY` |
| Limits | Slow without a capable computer | The provider's free-tier rate limits |

Open **AI settings** in the sidebar, choose the provider and model, then choose
**Connect AI**. Changing either one disconnects the previous model.
[ADR 0005](adr/0005-cloud-llm-provider-for-pii-work.md) explains the privacy
trade-off.

## Your first application

1. **Onboarding:** build a CV in the form, import one after connecting a model,
   or choose **Use a saved CV**. Every saved CV can be restored.
2. **Job Discovery:** read a careers page, search a job board or paste a
   description.
3. **Pipeline:** open a job and choose **Prepare application**.
4. **Draft Studio:** check the reordered CV. For an email, choose
   **Write it myself** or connect a model. Each job keeps its own edits.
5. Check every claim, download what you need, then fill in and submit the
   employer's form yourself. The [extension](../extension/README.md) can fill
   Greenhouse, Lever and Ashby forms.
6. Record the application in **Pipeline**.

## Find and compare jobs

**Pipeline** searches all saved jobs before it shows the first 25. Every word of
**Search text** must appear in the title, company or description. The count
above the list tells you how many jobs match.

A score is an estimate from 0 to 100: 40 points for recognized skills that your
CV also has, and 60 for similar wording. It does not predict a decision. Scores
belong to one CV and one version of the posting, so the app withholds a score
after either changes. Choose **Re-score matches** to update them.

Openings in different places stay separate. The same job from two sources is
shown once.

SmartRecruiters boards are read up to 250 jobs at a time. If more remain, the
notice tells you where to continue under **Import a company job board**.

## Track applications

Adding a job again with the same CV shows the existing application. A rejected or
withdrawn application stays closed.

An application marked **Applied** gets a follow-up reminder after a week. Snooze
counts from today, or from the reminder date if that is later. Notes that you
have not saved stay in the form while you use other screens, but not after you
close the browser.

## Write to a contact

Contact Finder suggests likely addresses, not confirmed ones. In **Draft Studio**,
fill in **Sender identity + opt-out** and approve the draft; the app then saves it
to Gmail and never sends it. If someone asks you to stop, enter their address
under **Someone asked you to stop?** and choose **Record opt-out**. The app
refuses later Gmail drafts to that address.
[Outreach limits](OPERATIONS.md#outreach-limits) lists the other checks.

## Build a CV and improve its readiness

In **Build or edit your CV**, enter your name and your actual skills, education,
roles, or projects. Add work/project entries with the count controls; entirely
blank entries are ignored. Choose **Update draft preview** to inspect the current
facts beside the editor: **PDF preview**, **Plain text** and **LaTeX source**.
Previewing needs no AI connection and does not save or activate a CV. Changing
facts hides outdated draft downloads until you update the preview.

Save with **Create CV and check readiness**. Edits
create a new saved profile, keeping the previous version available. A failed
database save leaves your active CV unchanged.

Unsaved builder edits stay in the current browser session when switching tabs
or navigating between screens. Save before refreshing or closing the browser.
Activating a different saved CV starts its editor from that CV's facts.

Draft downloads use your previewed edits; the saved-CV and tailored downloads
use their separately labelled profiles. **Download draft Overleaf ZIP** includes
`main.tex`, bundled fonts and their notices. [Upload the ZIP as a new Overleaf
project](https://docs.overleaf.com/managing-projects-and-files/uploading-a-project),
select **XeLaTeX** and `main.tex`, then edit the source there. You can also compile
it locally. Downloads contain readable personal data; uploading shares it with
Overleaf. CareerAgent generates escaped source and runs no TeX commands.

Review the compiled PDF: its pagination can differ from the app's preview.
Bundled fonts cover Latin, Greek and Cyrillic; other scripts may require suitable
fonts and layout changes in the source. Lossless Markdown/JSON exports remain
available when PDF generation fails. No export guarantees an ATS ranking.

**Local CV readiness** is a 100-point content checklist: name 10, usable email
15, skills 15, experience or projects 25, supporting details 15, education 10,
and complete entries 10. Project-only applicants can satisfy it. The checklist
explains each missing item; it does not verify qualifications or measure PDF
layout. **Job skill coverage** separately reports matched/missing recognized
skills for a selected job. Repeating or reordering facts cannot improve it.
Neither number is an external ATS score or a hiring prediction. Add a skill
only when you have it.

PDF exports use bundled offline fonts and preserve links, technologies and
project impact. Unsupported glyphs or scripts needing shaping/right-to-left
layout show a clear message; Markdown and JSON remain available with the
original text.

## Save application answers and prepare autofill

With a saved CV active in **Onboarding**, open **Application details** →
**Edit application details**. Supply only the answers you want to reuse:
country-scoped work eligibility, expected pay, availability, relocation or a
cover note. **Not answered**, **Yes** and **No** are distinct; blank pay/notice
stays unknown and an explicit zero is preserved. Save the details before
downloading them. Each saved CV has its own answers; creating a new CV snapshot
starts with unanswered details, so review them again.

**Export & Logs** previews the saved fields. Expected pay takes precedence over
minimum pay; if expected pay is blank, the preview explicitly identifies the
minimum fallback. Currency and period stay as stated, with no conversion.
Unsupported numeric precision is rejected instead of silently changing pay.
Voluntary demographic answers are excluded unless you save the sharing choice.
Unsaved changes remain in the current session and are excluded from downloads.

Choose **Include my CV PDF for resume upload** to embed the active CV. If PDF
generation or the 2 MB attachment limit fails, an identity/answers-only JSON
download remains available. The JSON and PDF contain readable personal data.
Load `extension/` through Chrome's **Load unpacked**, open the downloaded JSON
and paste it into **Import from CareerAgent** in the extension popup. Open the
supported form and choose **Autofill this page**, then review every field and
submit yourself. Unsupported/ambiguous questions need manual answers. An amber
outline marks each of these, and each identity field left blank because its
wording is unclear or about someone else, such as a referee's name. Hidden
non-file fields are skipped. Opening a posting or downloading a profile does
not change its application status.

## Refresh safely

Committed choices recover automatically after a browser refresh: the active
saved CV, selected DB-backed jobs, contacts, preferences and last page. AI/OAuth
clients, credentials, unsent drafts and approval state do not recover. Reconnect
your chosen model when needed.

The recovery file is encrypted beside your local artifacts. If it cannot be
read, the app explains the failure and preserves it. Fix the key/storage first,
or explicitly choose **Start a new saved workspace**; this retains a private
ciphertext backup and does not remove saved CVs/jobs. Explicit ZIP exports are
readable and include workspace contacts/preferences. This is recovery for one
trusted local user, not multi-user isolation or synchronization between tabs.
