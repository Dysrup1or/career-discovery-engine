"""Read-only checks for the local development environment."""
import importlib
from contextlib import closing
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path


def main():
    checks = {
        "Python 3.12": sys.version_info[:2] == (3, 12),
        "virtual environment": sys.prefix != sys.base_prefix,
        "Git on PATH": shutil.which("git") is not None,
    }
    try:
        importlib.import_module("pip")
        importlib.import_module("discovery")
        checks["pip and project import"] = True
    except ImportError:
        checks["pip and project import"] = False
    try:
        with tempfile.TemporaryDirectory() as directory:
            with closing(sqlite3.connect(Path(directory) / "doctor.sqlite")) as db:
                checks["temporary SQLite database"] = db.execute("select 42").fetchone() == (42,)
    except (OSError, sqlite3.Error):
        checks["temporary SQLite database"] = False
    print(f"Python: {sys.version.split()[0]} ({sys.executable})")
    print(f"SQLite: {sqlite3.sqlite_version}")
    for name, ok in checks.items():
        print(f"{'OK' if ok else 'FAIL'}: {name}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
