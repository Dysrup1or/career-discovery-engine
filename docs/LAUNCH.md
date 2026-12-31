# First session
Extract the folder to a new local, non-synced directory. In VS Code open the folder containing AGENTS.md itself. Use a local Codex chat with workspace write access and normal approvals. On Windows use PowerShell throughout. If VS Code already shows a WSL window, keep code under ~/src and use Linux tools throughout. Do not share a virtual environment across systems. No paid API, Docker, server, GitHub account or remote repository is needed for the initial build.

Optional before launch • Place a COPY of Career_Tracker.xlsx in private/inbox/ and, if desired, a redacted copy of Career_Bank.md there. Create those directories as needed. Never put originals in the project. Local Codex may see workspace content. Git ignore does not prevent that. For greater privacy use only the included synthetic data and generalized capability descriptions. Do not paste personal data into a prompt.

## Paste this in Codex once
Read AGENTS.md, STATUS.md and docs/LAUNCH.md. Act as implementation lead. Execute tickets 00 through 08 in docs/BUILD.md in dependency order, beginning at the first unfinished ticket. State a short plan, then implement in this session. Do not wait for routine confirmations or stop after planning. Use the ticket contracts and tests as acceptance criteria. Make reversible local decisions and record assumptions. Use a read-only reviewer subagent at the two specified checkpoints if available. Otherwise do a separate review pass. Use only the current ticket and relevant docs as context. Preserve working code and user files. For blocked external checks continue independent offline work, leave dependent features disabled, and record the exact unblock step. Keep checkpoints small. Report verified features, real versus synthetic counts, test commands and failures, next action and the exact daily command. Never claim completion based on mocks. No submissions or external writes.

## Resume after interruption or context limit
Read AGENTS.md and STATUS.md, inspect git status and the last diff, rerun the offline suite, then resume the first incomplete ticket from docs/BUILD.md under the launch instructions. Do not regenerate working modules. Retry blocked checks only if conditions changed. Continue all independent work.

## Fresh review prompt
Review only. Compare the implementation against docs/BUILD.md and docs/CONTRACT.md. Run offline tests using a temporary database. Try to trigger false closures, accidental rejections, duplicate export, private data exposure and a misleading success exit. Return reproducible findings by severity with file, line, impact and minimal failing test. Do not edit files or use the network.

## Repair prompt
Reproduce each confirmed finding with an offline regression test, make the smallest fix, rerun the full suite and smoke demo, and update STATUS.md. Keep unresolved findings visible. Continue the remaining tickets.

## Environment preflight for the coordinator
Check the folder and parent Git root before initializing. Never initialize inside another repo or stage unrelated work. In a fresh isolated folder run git init -b main. Check git status --short and git check-ignore private/inbox/test.xlsx data/test.sqlite exports/test.jsonl. If Git is unavailable continue offline without commits. If Python 3.12 is absent report the missing prerequisite. Use the official Python installer for this OS with user approval only. No system-wide edits. Reuse a compatible venv. Never overwrite an existing incompatible environment.

PowerShell in the project root
```powershell
git --version
py -3.12 --version
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m unittest discover -v
.\.venv\Scripts\python.exe -m discovery.demo
```
If the launcher is absent use python after checking its version. Activation and execution policy changes are unnecessary.

WSL, Linux or macOS
```bash
git --version
python3.12 --version
python3.12 -m venv .venv
.venv/bin/python -m unittest discover -v
.venv/bin/python -m discovery.demo
```
Expect six tests on first launch and active, active, missing, presumed_closed, active in the demo. If Git identity is configured, checkpoint the reviewed starter and each verified ticket locally using explicit paths and git diff --cached. Otherwise keep the status log and show the pending diff. Do not invent an identity.
