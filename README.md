# Career Discovery Engine

An offline-first prototype for collecting permitted public vacancies, reviewing evidence, and prioritizing opportunities. Scores support exploration; they do not qualify a lead or authorize an application.

## Architecture and providers

- **Intake and storage:** Python 3.12, SQLite, validated CSV employer intake, and local read-only Career Bank/Tracker reconciliation.
- **Sources:** bounded NYC Open Data sampling and a Jobicy/verified-board Lever pilot. Greenhouse snapshot normalization is tested offline; it is not a live provider. Unverified boards remain disabled.
- **Screening:** lexical E001 and contextual E002 screening preserve source identifiers, compensation and requirement evidence, history dispositions, conflicts and employer alternatives.
- **Delivery:** offline repackaging of saved E002 results into a self-contained HTML review, structured qualification JSON, checksummed manifest and portable ZIP.

## Windows setup and verification

Use native PowerShell and the existing Python 3.12 environment from the project root:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
.\.venv\Scripts\python.exe -m unittest discover -v
.\.venv\Scripts\python.exe -m discovery.demo
```

The suite and demo are offline; the clean clone contains no operational data. See [environment](docs/ENVIRONMENT.md), [recovery](docs/RECOVERY.md), and [build status](STATUS.md).

## Open the latest review

Double-click **Open Latest Review.cmd** to open the dashboard or run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\open-latest.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\open-latest.ps1 -Dashboard
```

The first command opens File Explorer. The second opens the self-contained dashboard in the default browser. See [delivery and decision input](docs/DELIVERY.md) for packaging, checksums and recovery.

## Privacy and roadmap

Keep private inputs, author preferences, vacancy snapshots, databases, application history and exports local and out of Git. A verified private GitHub repository is for development code and sanitized documentation only. See [publication workflow](docs/PUBLICATION.md). No accounts or credentials are used by discovery providers; no outreach, submissions, tracker writes, scheduling or deployment are performed.

This is not production-ready. Open work includes qualification modality and compensation accuracy, geographic validation, cross-provider duplicates, and independent operating results. See [experiment history](docs/EXPERIMENTS.md) and the [build tickets](docs/BUILD.md).

## Independent discovery review

Start with the [review brief](docs/DISCOVERY-REVIEW.md) and [bounded G6 results](docs/E003-G6.md). The public repository includes code, synthetic tests, and aggregate evidence, not candidate inputs, application history, raw vacancy captures, or qualification packages.
