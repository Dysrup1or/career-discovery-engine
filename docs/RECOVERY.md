# Recovery

Restore the project into a local, non-synced directory. Restore private inputs and databases separately from their own backups; never add them to Git. Install official Git for Windows and Python 3.12 including the launcher, then open a new PowerShell in the project root and run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
.\.venv\Scripts\python.exe -m unittest discover -v
.\.venv\Scripts\python.exe -m discovery.demo
```

The bootstrap does not install system tools or alter an existing incompatible environment. If it reports an incompatible `.venv`, preserve that directory elsewhere or under a separately ignored name before rerunning. It installs no packages because the starter declares no external dependencies. Review any future dependency lock and installation instructions before installing packages. On Linux use a separate Linux workspace and `sh scripts/bootstrap.sh`; this path is not yet verified.

For an interrupted output promotion, follow [delivery recovery](DELIVERY.md#interruption-recovery). Restore the private SQLite database, snapshots, local policy, decisions and exports from your local backups, not GitHub.
