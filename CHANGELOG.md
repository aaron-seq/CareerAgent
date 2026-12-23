# Changelog

Notable changes for people who use or maintain CareerAgent. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). There is no tagged
release yet, so everything since the project started is under **Unreleased**.

## [Unreleased]

### Added

- One command, `python3 -m scripts.setup`, creates the environment and installs
  the reviewed dependencies.
- Autofill for Greenhouse, Lever and Ashby forms, with answers you review and
  save first.
- A CV builder with PDF, Markdown, JSON, LaTeX and Overleaf export
  ([#88](https://github.com/aaron-seq/CareerAgent/issues/88)).
- Pipeline filters for text, location and source, with the full number of
  matches shown ([#74](https://github.com/aaron-seq/CareerAgent/issues/74)).
- Emails you write yourself, without AI, and a place to record people who asked not
  to be contacted.
- Pay, warning signs and place on job and application cards, and skills from
  accounting, sales, nursing and warehouse work.
- Issue forms, a code of conduct, a development container and a workflow that
  drafts releases.

### Changed

- The database upgrades itself when the app starts, after making a private
  backup copy.
- The app answers only on the computer it runs on. To open it from another
  device on a network you trust, start it with `--server.address=0.0.0.0`.
- The README, roadmap and guides are shorter. Dated reports moved out of the
  repository tree and stay readable in [Git history](docs/README.md).
- Python 3.11 installations need 3.11.5 or newer.
- `scripts.send_digest` prints the digest only with `--dry-run`.

### Removed

- Unfinished A/B testing of CV variants, which nothing in the app used
  ([#35](https://github.com/aaron-seq/CareerAgent/issues/35)).

### Fixed

- **Jobs:** openings in different places are no longer hidden as duplicates
  ([#67](https://github.com/aaron-seq/CareerAgent/issues/67)), and applying in one
  place does not block the same role in another
  ([#75](https://github.com/aaron-seq/CareerAgent/issues/75)). Importing a page
  again updates its jobs instead of copying them, and two employers no longer
  overwrite each other or share company details
  ([#96](https://github.com/aaron-seq/CareerAgent/issues/96),
  [#97](https://github.com/aaron-seq/CareerAgent/issues/97)). Titles, places and
  company names in every script are kept. If you had hidden an employer whose name
  is not in Latin letters, check that it is still hidden. Ranges such as "$60-80k"
  and currencies such as CAD are read correctly, and unclear salary text gives no
  number ([#98](https://github.com/aaron-seq/CareerAgent/issues/98)).
- **Scores:** a saved score belongs to one CV and one version of the job, and is
  marked when either changes
  ([#73](https://github.com/aaron-seq/CareerAgent/issues/73)).
- **Applications:** adding a job again shows the existing application instead of
  an error ([#70](https://github.com/aaron-seq/CareerAgent/issues/70)). Notes
  survive navigation ([#68](https://github.com/aaron-seq/CareerAgent/issues/68)),
  reminders snooze into the future
  ([#69](https://github.com/aaron-seq/CareerAgent/issues/69)), and exports name
  the CV each application used
  ([#71](https://github.com/aaron-seq/CareerAgent/issues/71)).
- **CVs:** every saved CV can be restored
  ([#72](https://github.com/aaron-seq/CareerAgent/issues/72)), and the app says
  when a long CV was only partly read.
- **Drafts:** the last edit and the chosen job are kept when you leave Draft
  Studio.
- **Autofill:** a field is filled only when its label, type and section agree
  ([#65](https://github.com/aaron-seq/CareerAgent/issues/65)), and your existing
  selections are kept ([#66](https://github.com/aaron-seq/CareerAgent/issues/66)).
- **Screens:** text from postings, contacts and models is shown exactly as it was
  written, and each page opens at its top.
- **Setup:** it can be run again after a missing Ubuntu package stopped it.
- **Files:** a failed save leaves the previous file intact
  ([#89](https://github.com/aaron-seq/CareerAgent/issues/89),
  [#92](https://github.com/aaron-seq/CareerAgent/issues/92),
  [#93](https://github.com/aaron-seq/CareerAgent/issues/93),
  [#99](https://github.com/aaron-seq/CareerAgent/issues/99)).
- **Job links:** a pasted link is read under CareerAgent's own name and only
  where the site allows it, and careers pages that moved are followed.
- **AI and search:** a model, search or feed that fails is reported instead of
  looking like an empty result. A short cloud rate limit is waited out once
  ([#17](https://github.com/aaron-seq/CareerAgent/issues/17)).

### Security

- Dependencies updated to releases that fix known vulnerabilities. One
  [Pillow advisory](requirements/locks/README.md#security-driven-compatibility-change)
  has no fixed release yet; the app does not use the affected module.
- Streamlit no longer reports usage statistics to its own servers.
- Pasted job links are logged without their query, fragment or credentials, PDF
  errors without the file's text, and feed errors no longer repeat the request
  address.
