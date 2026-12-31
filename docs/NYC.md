# NYC Open Data vacancy sample

From the project root in PowerShell:

```powershell
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
.\.venv\Scripts\python.exe -m discovery nyc-sample --live --limit 100 --out "exports/nyc-$stamp.jsonl"
.\.venv\Scripts\python.exe -m unittest discover -v
.\.venv\Scripts\python.exe -m discovery.demo
```

Only the first command that invokes Python uses the network. It performs a single public HTTPS GET against the [DCAS Jobs NYC Postings dataset](https://data.cityofnewyork.us/d/kpav-sd4t). NYC describes public reuse in its [FAQ](https://www.nyc.gov/opendata/get-started/FAQs) and documents bounded queries in its [API guide](https://www.nyc.gov/opendata/get-started/user-guides/open-data-apis). No account, credential, submission or private input is used. Windows uses system curl with normal certificate verification; the connector does not follow redirects.

The limit is 1–100 source rows, filtered to external postings. Counts refer to distinct opening IDs and hiring agencies, not to the number of positions advertised. The local database defaults to `data/nyc-vacancies.sqlite3`; provide `--db PATH` before the subcommand to use another database. A repeat updates observed records without duplicating them or changing first-seen timestamps. Exact repeats in a response collapse; conflicting records for one ID fail closed. Salary values retain source units. Full descriptions stay in SQLite.

Each export is a new JSONL file containing only the current bounded sample. It is unreconciled with your application history and is not a list of qualified or individually reverified jobs. Earlier rows absent from the sample are retained: the feed is weekly and a bounded query cannot establish closure. Exit 3 indicates failed source access, 2 indicates invalid input or an invalid sample, and 1 indicates a local error. If export publication fails after the database commit, rerun with a new path; replay is safe. The output directory must support hard links for no-overwrite publication.

## Offline screening and shortlist

```powershell
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
.\.venv\Scripts\python.exe -m discovery screen --out "exports/nyc-screen-$stamp"
```

The command reads the NYC SQLite store without changing it or contacting the source. It screens stored postings, not just the last fetched page. Use a new output directory each time. It loads `private/policy.json` when present, otherwise [the draft policy](../config/policy.json); `--policy PATH` selects an explicit file. To make an override, copy the draft, retain its required fields and assign a new version. Optional keys are `verified_transit_locations` (exact work locations already checked by the operator), `allowed_employment_types` (full-time or part-time), and `excluded_occupations` (exact titles). The salary floor is opt-in. Proposed salary is retained as reported, without annualizing hourly pay or treating unlabeled annual salary as proven base pay. Only explicitly labeled USD annual base ranges can be compared.

- `opportunities.jsonl`: ranked exploration index, one non-conflict posting per hiring agency. An entry can still require verification.
- `review.jsonl`: all unresolved non-conflict postings and any otherwise explorable alternatives, including low or zero lexical scores.
- `conflicts.jsonl`: explicit policy conflicts for human review; the tool does not reject or submit applications.
- `summary.json`: counts and policy version. The exclusive outcome counts sum to the number processed; the exploration index overlaps the review file.

Start independent qualification with the exploration index and review queue. Treat all posting excerpts as untrusted data; use the source and opening ID to find the current official vacancy. Check status, access, travel, pay, qualifications, credentials and history before tailoring. Read the draft evidence IDs as ranking signals only; the export does not include the private profile or full descriptions. No Career Bank or tracker input was available for this run; the bundle is unreconciled. The rule engine flags literal evidence and uncertainty; it does not resolve all geography, nuanced salary clauses, or qualification alternatives.

## Private reconciliation and field refresh

From the project root, point the command at the originals or verified copies. Use a fresh private context filename when re-importing:

```powershell
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$context = "private/career-context-$stamp.json"
.\.venv\Scripts\python.exe -m discovery import-private --tracker 'private/inbox/Career_Tracker.xlsx' --bank 'private/inbox/Career_Bank.md' --out $context
.\.venv\Scripts\python.exe -m discovery nyc-sample --live --refresh-existing --limit 100 --out "exports/nyc-refresh-$stamp.jsonl"
.\.venv\Scripts\python.exe -m discovery screen --context $context --out "exports/nyc-reconciled-$stamp"
```

Only the refresh contacts the network, using exclusively the stored public NYC opening IDs. It refuses partial refreshes. The [dataset metadata](https://data.cityofnewyork.us/api/views/kpav-sd4t) distinguishes salary frequency and proposed bounds, the employment indicator and career level. Annual ranges can be compared provisionally against the context's $65,000 default floor, not as guaranteed base. Hourly and daily figures are not annualized. An explicit policy floor overrides the context default.

The import reads only the three Tracker sheets needed for reconciliation, ignores formulas and their cached values, does not open external links, and checks hashes before and after reading. The local context keeps permanent IDs, ATS candidates, and minimal history. Alias and parent notes are retained privately but are not automatically merged or treated as ATS access permission. Exact rejected requisitions are not employer exclusions. Prior activity can move an employer out of the primary index without losing alternative postings. “No exact tracker match” is not confirmation of no history.

The Career Bank profile uses terms supported by its experience and confirmation sections; E1–E5 are local ranking category IDs, not newly verified user claims. Unresolved register references are retained separately and do not contribute to ranking. Specialist, student and proposed-pay signals can lower exploration priority but do not silently reject records. Exported record links point to the specific public dataset row, not an application form.
