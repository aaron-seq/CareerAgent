# Job sources

[Overview](../README.md) | [Usage](USAGE.md) | [Architecture](../ARCHITECTURE.md)

What each source adapter relies on, and which sites are deliberately not
supported. Endpoints and terms were last checked in July and August 2026. They
change, so read the provider's current documentation before relying on a quota.

## Company boards

Implemented in `core/ingestion/ats.py`. None needs a key.

| Source | Endpoint | Behavior to know |
|---|---|---|
| Greenhouse | `boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true` | One response with full descriptions; no pagination. |
| Lever | `api.lever.co/v0/postings/{company}?mode=json` | `descriptionPlain` is clean text; `workplaceType` marks remote. |
| Ashby | `api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true` | Best salary coverage of the six. |
| SmartRecruiters | `api.smartrecruiters.com/v1/companies/{slug}/postings` | See below. |
| Recruitee | `{slug}.recruitee.com/api/offers/` | A wrong slug is a JSON 404, not a DNS error, because the host is a wildcard. |
| Workable | `apply.workable.com/api/v1/widget/accounts/{slug}?details=true` | Dormant accounts answer 200 with no jobs. An empty result does not prove a wrong slug. |

**SmartRecruiters.** A wrong slug returns HTTP 200 with `totalFound: 0`, and the
slug is often not the brand name (`Ubisoft` finds nothing; `Ubisoft2` works), so
never infer it. The list has no descriptions; each posting costs one more
request. An import stops after 250 unique jobs or 20 list pages by default
(maximum 1,000 jobs and 100 pages) and reports the offset to continue from.

## Aggregators

Implemented in `core/ingestion/aggregators.py` and `core/ingestion/boards.py`.

| Source | Key | Keyword search | Behavior to know |
|---|---|---|---|
| Adzuna | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | yes | 25 requests a minute, 50 results a call. Sources disagree on the monthly quota; read the live terms. |
| The Muse | optional `THEMUSE_API_KEY` | `category` only | 500 requests an hour without a key, 3,600 with one. |
| Remotive | none | yes | Asks for about four fetches a day; listings are delayed 24 hours. |
| Arbeitnow | none | no | A sparse `job_types` list arrives as an object keyed by index. |
| Jobicy | none | `tag` | |
| RemoteOK | none | no | About 100 recent jobs. Element 0 is a legal notice, not a job. |
| Himalayas | none | search endpoint only | |

**Attribution is a condition of use.** RemoteOK requires a direct, followed link
back. Remotive, Jobicy and Arbeitnow ask for credit. `ATTRIBUTION` in
`boards.py` holds the notices that the app shows with each posting.

Any other careers page is read through its public `schema.org/JobPosting` data
(`core/fetching/`), after checking `robots.txt`.

## Not supported, on purpose

| Site | Why |
|---|---|
| LinkedIn, Indeed, Glassdoor | Their terms prohibit automated access, and automating a logged-in session risks the person's account. |
| Wellfound | No public API. Job pages sit behind a bot challenge with no structured data, and both its terms and `robots.txt` exclude automated reading. |
| Foundit | Refused every automated request with a 403, including its homepage. |
| USAJOBS | Possible, but its terms limit use to the registering organization. Worth revisiting only if US federal jobs are wanted. |

The app has no adapter for these sites. Its web and contact searches use
DuckDuckGo, whose results can include their links and snippets.

For these sites, open the posting in your own browser, copy the text and use
**Job Discovery → Paste Job Description**. Matching, tailoring and tracking
work the same way. Many startups listed on Wellfound also publish a Greenhouse,
Lever or Ashby board that the app can import.

## Check the live sources

Ordinary tests never contact a provider. To check deliberately:

```bash
python -m scripts.live_url_smoke --live --output live-results.json
python -m scripts.live_url_smoke --live --sources greenhouse lever --output ats-results.json
```

Each source is limited to three requests, a 15-second timeout and 12 MiB per
response. The last recorded run, on 2026-10-17, read eight sources and parsed
1,535 postings ([evidence](https://github.com/aaron-seq/CareerAgent/blob/e461aaeac996237040d2308149daa314e18d2466/docs/validation/live-url-results-2026-10-17.json)).
It checked fields and links, not application pages.
