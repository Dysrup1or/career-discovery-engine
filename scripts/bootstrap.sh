#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
command -v git >/dev/null || { echo 'Git is required.' >&2; exit 1; }
if [ ! -x .venv/bin/python ]; then
    [ ! -e .venv ] || { echo 'Existing .venv is incompatible; preserve it and resolve manually.' >&2; exit 1; }
    command -v python3.12 >/dev/null || { echo 'Python 3.12 is required.' >&2; exit 1; }
    python3.12 -m venv .venv
fi
.venv/bin/python -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) and sys.prefix != sys.base_prefix else 1)' || { echo 'Existing .venv is not Python 3.12; it was not changed.' >&2; exit 1; }
exec .venv/bin/python -m scripts.doctor
