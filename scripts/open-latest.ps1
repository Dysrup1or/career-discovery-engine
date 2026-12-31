param([switch]$Dashboard)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$latest = Join-Path $project 'exports\latest'
$review = Join-Path $latest 'Review.html'
if (-not (Test-Path -LiteralPath $review -PathType Leaf)) {
    throw "No validated review found at '$review'. See docs/DELIVERY.md."
}
if ($Dashboard) {
    Invoke-Item -LiteralPath $review
} else {
    Start-Process -FilePath explorer.exe -ArgumentList ('"' + $latest + '"')
}
