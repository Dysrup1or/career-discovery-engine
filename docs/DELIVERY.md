# Private output delivery

From the project root, repackage the existing E002 archive without contacting providers or reranking:

```powershell
.\.venv\Scripts\python.exe -m discovery.delivery --code-checkpoint (git rev-parse HEAD)
```

The default input is the saved E002 archive. Use `--source` to select a different verified E002 export directory; use `--screen-checkpoint` when it was screened at a different checkpoint. The input is read-only; duplicate identifiers, changed shortlist rows or mismatched counts fail closed. The CLI prints absolute paths and a copyable Explorer command.

Each validated output is archived under `exports/runs/<run-id>/`, then copied to `exports/latest/`. Do not edit latest in place. `Review.html` runs without other files or network access; its public vacancy links are optional. `Qualification_Package.json` retains posting evidence, rank, conflicts and only the history disposition, never private Tracker identifiers. `Manifest.json` records source dates, code hashes, provenance and file digests. `Review_Package.zip` contains the self-contained review, qualification JSON, and an internal manifest; only the outer manifest hashes the ZIP itself. Nothing in these directories belongs in Git.

## Qualification decisions

The default is exploration only. Place independent decisions in the ignored `private/inbox/Qualification_Decisions.json` and explicitly supply `--decisions private/inbox/Qualification_Decisions.json` to package them. Its top-level `review_sha256` must match the exact archived review JSONL bytes, and `decisions` must contain unique provider `source`/ `job_id` pairs. Each ready decision must record:

- `independently_qualified: true` only after checking current status, location, compensation and mandatory requirements.
- `history_reconciled: true` and `history_disposition: "clear_for_preparation"` after checking the authoritative Tracker.
- `verified_at` as an ISO 8601 datetime with offset and `evidence_url` as a credential-free HTTPS source.

Archived hard conflicts and blocking history cannot be bypassed. The adapter records the operator's decision; it does not verify its truth. `Builder_Ready.json` is absent unless at least one explicit, independently qualified and reconciled decision passes those checks. No Tracker writes occur.

## Interruption recovery

Validation and archive creation precede promotion. A caught promotion failure restores the previous latest. If the process or machine was interrupted during promotion, confirm the writer is gone. Keep `exports/runs/` intact. If latest is absent and `exports/.latest-previous` is present, verify it against the corresponding archived manifest and rename it back to latest. If both are present, check latest against its run and move the previous directory aside. Remove the empty `exports/.delivery-lock` only after verifying there is no writer. Do not delete archived runs.
