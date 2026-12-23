# Security policy

## Supported versions

CareerAgent has no tagged releases yet. Security fixes land on `main`; please
reproduce a problem on the latest `main` before reporting it.

## Reporting a vulnerability

**Do not put exploit details, credentials or personal data in a public issue.**

1. If the repository's [Security tab](https://github.com/aaron-seq/CareerAgent/security)
   shows **Report a vulnerability**, use it. The report stays private.
2. Otherwise, contact the [repository owner](https://github.com/aaron-seq)
   privately through their GitHub profile. If you find no private contact there,
   open an issue titled "Security contact request" with no details, and wait for
   a private channel.

Include the commit you tested, what an attacker needs and gains, and the
smallest reproduction you can build with synthetic data. This is a volunteer
project with no guaranteed response time and no bug bounty.

## What the app protects

CareerAgent is built for **one trusted person on their own computer**. It has no
login and no separation between users, so do not expose it to a network.

| Area | Behavior |
| --- | --- |
| Encrypted at rest | CV, contact and draft payloads, saved application answers, workspace recovery and local JSON artifacts. |
| Not encrypted | Some database metadata, such as names, profile links, subjects and notes ([#42](https://github.com/aaron-seq/CareerAgent/issues/42)), and every file you export. |
| Encryption key | A private local file, or `CAREERAGENT_ENCRYPTION_KEY`. Anyone with the key and the database can read the data. |
| Sent off the machine | Job-board queries, requests for pages you ask it to read, web and contact searches, DNS lookups of recipients' mail domains, optional Groq prompts (these can contain CV text), optional Gmail drafts and optional digest messages. |
| Browser extension | Runs on the Greenhouse, Lever and Ashby pages in its manifest, stores the profile in `chrome.storage.local` and makes no network requests. |

Fetching job pages, including after a redirect, is not yet restricted to public
addresses ([#41](https://github.com/aaron-seq/CareerAgent/issues/41)). That
matters most if you host the app for others, which is not supported.

[Operations](docs/OPERATIONS.md) covers keys, backups and recovery. The
[October 2026 audit](https://github.com/aaron-seq/CareerAgent/blob/e461aaeac996237040d2308149daa314e18d2466/docs/SECURITY_AUDIT.md)
records earlier findings and how they were fixed.
