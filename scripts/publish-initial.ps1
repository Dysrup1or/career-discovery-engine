# Publish only the audited, independent root; never push local main.
$ErrorActionPreference = 'Stop'
$env:GH_PROMPT_DISABLED = '1'
$env:GIT_TERMINAL_PROMPT = '0'
$root = (Resolve-Path -LiteralPath (Split-Path -Parent $PSScriptRoot)).Path.Replace('\','/')
$repository = 'Dysrup1or/career-discovery-engine'
$url = "https://github.com/$repository.git"
$ghCommand = Get-Command gh.exe -ErrorAction SilentlyContinue
$gh = if ($ghCommand) { $ghCommand.Source } else {
    $candidate = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages\GitHub.cli_Microsoft.Winget.Source_8wekyb3d8bbwe\bin\gh.exe'
    if (Test-Path -LiteralPath $candidate -PathType Leaf) { $candidate } else { throw 'GitHub CLI not found.' }
}
$local = git -C $root -c "safe.directory=$root" rev-parse --verify refs/heads/publication
if ($LASTEXITCODE -ne 0 -or $local -notmatch '^[a-f0-9]{40}$') { throw 'Missing audited publication branch.' }
$lineage = git -C $root -c "safe.directory=$root" rev-list --parents $local
if ($LASTEXITCODE -ne 0 -or @($lineage).Count -ne 1 -or $lineage -ne $local) {
    throw 'This initial publisher accepts exactly one audited root commit.'
}
$account = & $gh api user --jq .login
if ($LASTEXITCODE -ne 0 -or $account -cne 'Dysrup1or') { throw 'Sign in to GitHub CLI as Dysrup1or first.' }
# Capture the API error for a status-only decision; never echo diagnostics containing credentials.
$ErrorActionPreference = 'Continue'
$metadata = & $gh api "repos/$repository" --jq '[.full_name,.visibility,.default_branch] | @tsv' 2>&1
$githubStatus = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($githubStatus -ne 0) {
    if (($metadata | Out-String) -notmatch 'HTTP 404\b') { throw 'Repository lookup failed; no changes made.' }
    & $gh repo create $repository --private --description 'Offline-first career discovery and review tooling'
    if ($LASTEXITCODE -ne 0) { throw 'Private repository creation was not confirmed.' }
    $metadata = & $gh api "repos/$repository" --jq '[.full_name,.visibility,.default_branch] | @tsv'
    if ($LASTEXITCODE -ne 0) { throw 'Could not verify repository identity and visibility.' }
}
$parts = $metadata -split "`t"
if ($parts[0] -cne $repository -or $parts[1] -cne 'private' -or $parts[2] -cne 'main') {
    throw 'Unexpected destination owner, visibility or default branch.'
}
$helper = 'credential.helper=!"' + $gh.Replace('\','/') + '" auth git-credential'
$gitArgs = @('-C', $root, '-c', "safe.directory=$root", '-c', 'credential.helper=', '-c', $helper)
$refs = @(git @gitArgs ls-remote --refs $url)
if ($LASTEXITCODE -ne 0) { throw 'Could not inspect remote refs.' }
$expected = "$local`trefs/heads/main"
if ($refs.Count -eq 0) {
    $rules = & $gh api "repos/$repository/rules/branches/main" --jq length
    if ($LASTEXITCODE -ne 0 -or $rules -ne '0') { throw 'Could not confirm the branch is unrestricted; inspect repository rules.' }
    git @gitArgs push $url "${local}:refs/heads/main"
    if ($LASTEXITCODE -ne 0) { throw 'Initial publication was not confirmed.' }
} elseif ($refs.Count -ne 1 -or $refs[0] -ne $expected) {
    throw 'Remote has different history or additional refs; do not overwrite it.'
}
$remote = git @gitArgs ls-remote --exit-code --refs $url refs/heads/main
if ($LASTEXITCODE -ne 0 -or $remote -ne $expected) { throw 'Remote verification failed.' }
Write-Output "Verified private $url publication -> main $local"
