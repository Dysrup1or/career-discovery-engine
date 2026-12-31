# Development environment

Use native Windows PowerShell and Python 3.12. Reuse the project interpreter at `.venv\Scripts\python.exe`. SQLite is included with Python. Install Git for Windows separately; the prototype requires no third-party Python dependencies.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
.\.venv\Scripts\python.exe -m unittest discover -v
.\.venv\Scripts\python.exe -m discovery.demo
```

The process-only policy override does not change system policy. Restart the shell after installing tools to pick up PATH changes. Use a per-command safe-directory exception only when necessary for the exact verified project path; never change global trust rules.

POSIX bootstrap is available but has not been verified in a Linux checkout. Use a separate environment for WSL. See [recovery](RECOVERY.md) before reusing or replacing any existing environment. GitHub CLI is for [development publication](PUBLICATION.md) only; provider runs and the offline suite do not require it.
