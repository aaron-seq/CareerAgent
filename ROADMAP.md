# Roadmap

What the project is working on, what comes next and what it will not do. Issues
hold the details and acceptance criteria. Order can change as people report
problems; this is not a promise of dates.

CareerAgent is for **one person who wants to apply carefully**: find suitable
jobs, prepare truthful material, and keep track, on their own computer.

## Now: make the current workflow dependable

Goal: nothing a person saves is lost, mislabeled or silently out of date.

- Identity, storage, score, tracking and autofill fixes listed under
  **Unreleased** in the [changelog](CHANGELOG.md).
- A first tagged release, so people can install and report against a version.
- Check autofill on a live Ashby form
  ([#13](https://github.com/aaron-seq/CareerAgent/issues/13)) and Gmail drafts
  with a real account ([#14](https://github.com/aaron-seq/CareerAgent/issues/14)).
  Both need a person with the right account.

## Next: trust in what the app says and stores

| Work | Why | Issue |
| --- | --- | --- |
| Show which CV fact supports each generated sentence, and measure it on invented examples | A true number can still be attached to the wrong achievement | [#43](https://github.com/aaron-seq/CareerAgent/issues/43) |
| Encrypt the remaining names, links, subjects and notes in the database | CV text is encrypted but these labels are not | [#42](https://github.com/aaron-seq/CareerAgent/issues/42) |
| Send the last direct calls in `app.py` through `core/facade.py` | One tested entry point; useful with or without a new interface | [#12](https://github.com/aaron-seq/CareerAgent/issues/12) |

## Later: only if the need is shown

| Idea | What would justify it | Issue |
| --- | --- | --- |
| Replace Streamlit with React and FastAPI | #12 finished, plus reported problems that Streamlit cannot solve. It would replace every screen and add a second language to maintain. | [#78](https://github.com/aaron-seq/CareerAgent/issues/78) |
| Hosting for more than one person | Real demand. It first needs login, separate data per person and limits on which addresses the app may fetch. | [#41](https://github.com/aaron-seq/CareerAgent/issues/41) |

## Not planned

| Idea | Why not |
| --- | --- |
| Submitting applications without a person | The person must check what is sent in their name. |
| Automating LinkedIn, Indeed, Glassdoor or bot-protected sites | Terms prohibit it and it puts the person's account at risk. See [job sources](docs/JOB_SOURCES.md#not-supported-on-purpose). |
| Adding skills or experience to match a job | The app only reorders what the person wrote. |
| Using a language model to guess unknown form fields | A wrong answer is worse than a blank one that is clearly marked. |
| A/B testing of CV variants | One person's applications are too few to compare fairly, and nothing in the app used the unfinished code ([#35](https://github.com/aaron-seq/CareerAgent/issues/35)). |

## Suggest something

[Open a feature request](https://github.com/aaron-seq/CareerAgent/issues/new/choose)
and describe what you were trying to do. Real examples change this page.

The [original phased plan](https://github.com/aaron-seq/CareerAgent/blob/627a8b34fcdce134a0a922665902b0855c147184/ROADMAP.md)
is kept in Git history.
