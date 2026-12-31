$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw 'Git is required on PATH.' }
$venv = Join-Path (Get-Location) '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venv)) {
    if (Test-Path -LiteralPath '.venv') { throw 'Existing .venv is incompatible; preserve it and resolve manually.' }
    if (-not (Get-Command py -ErrorAction SilentlyContinue)) { throw 'Install Python 3.12 and its launcher first.' }
    & py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed.' }
}
& $venv -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) and sys.prefix != sys.base_prefix else 1)'
if ($LASTEXITCODE -ne 0) { throw 'Existing .venv is not Python 3.12; it was not changed.' }
& $venv -m scripts.doctor
exit $LASTEXITCODE
