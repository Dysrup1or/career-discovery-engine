# Private-sector vacancy pilot

From the root in PowerShell, with a prepared private context (see [NYC.md](NYC.md)):

```powershell
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
.\.venv\Scripts\python.exe -m discovery sector-pilot --live jobicy --limit 100 --snapshot "data/jobicy-$stamp.json"
.\.venv\Scripts\python.exe -m discovery sector-pilot --live lever --snapshot "data/lever-$stamp.json"
.\.venv\Scripts\python.exe -m discovery sector-pilot --replay --snapshot "data/jobicy-$stamp.json"
.\.venv\Scripts\python.exe -m discovery screen --sector --context private/sector-context.json --out "exports/sector-$stamp"
```

The first two commands perform public GETs only. Use a fresh snapshot path for a live run. Replay makes no requests and does not duplicate IDs or refresh observation timestamps. All snapshots and the separate SQLite store, `data/private-sector.sqlite3`, are ignored. Do not overwrite or delete the local database to circumvent the Jobicy polling guard.

## Source decisions and bounds

- [Jobicy documentation and fair use](https://jobicy.com/jobs-rss-feed) permit normal public career-tool integrations with attribution. The pilot uses no key and keeps the original public Jobicy listing URL. It uses `geo=usa` per the [location taxonomy](https://jobicy.com/api/jobs?get=locations), and `business,supporting,management,project-management,seller,marketing` per the [industry taxonomy](https://jobicy.com/api/jobs?get=industries). At most 100 listings per traversal; cursor pages use the same search filters and are spaced two seconds apart, with a five-page ceiling. A persistent one-hour floor applies even after failed attempts. On a denial, rate limit or server error, stop; do not automatically retry. Check the provider's server-directed wait before retrying a rate-limited run. Leaving the seven-day feed is not a closure signal.
- [Lever Postings API](https://github.com/lever/postings-api) explicitly allows third-party retrieval of published postings. Live activation is limited to the exact public board tokens from local Tracker candidates that were independently corroborated by [Contentsquare](https://contentsquare.com/careers/), [Kpler](https://www.kpler.com/company/careers), [WorkWave](https://www.workwave.com/careers), [Nitra](https://nitra.com/careers), and [FloQast](https://www.floqast.com/careers). FloQast's careers-page integration sets `accountName` to `floqast`. Other tokens remain disabled. The pilot traverses pages of 50 sequentially, two seconds apart, with a 10-page ceiling per board. A repeated, malformed or incomplete board is not persisted as complete. A failed board does not discard prior successful boards. The pilot does not infer closures for Lever, either.

## Read the exports

`opportunities.jsonl` is the top 15 plausible, nonconflict exploration entries, at most one per matched employer or exact normalized employer name. `review.jsonl` retains unresolved postings and alternatives, including prior applications and exact rejected requisitions. `conflicts.jsonl` records explicit conflicts, not application rejections. `summary.json` counts provider posting IDs, employer-identity categories and reconciliation outcomes. Cross-provider IDs are not proof that jobs differ; compare the employer's current posting before any application. A Jobicy company profile ID is not independent employer verification.

An advertised USD annual range entirely below the floor is flagged separately from an unverified, overlapping, non-USD or hourly range. Even a range above the floor is not proof of guaranteed base. Source text, Career Bank evidence IDs and Tracker results are preliminary signals. Verify availability, NY eligibility or commute, pay, and qualifications independently. Full source data and private context stay local.
