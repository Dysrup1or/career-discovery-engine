# Private GitHub publication

Target: `Dysrup1or/career-discovery-engine`, **private**. Zero operational files belong on GitHub. Do not infer privacy from the URL or from authenticated access.

## Initial migration

The original local `main` retains the pre-audit history. That history contains user-specific file paths, policy preferences, and source-record diagnostics; do not push it, its tags, or any ref that can reach it. The first publishable branch is `publication`, a separate root commit with the audited project tree, not a rewrite of local history. GitHub `main` will point to that clean lineage. Report different local-development and publication SHAs even when the trees match.

The portable project has a synthetic policy, not the operator's policy. The existing local policy and diagnostic posting identifiers were preserved under the ignored private directory. The Greenhouse normalizer and its fixture tests are included because existing provider code imports it; this does not enable a new live provider.

If the CLI is not authenticated, open a new native PowerShell and sign in as the intended owner:

```powershell
gh auth login --hostname github.com --git-protocol https --web
gh api user --jq .login
```

Once authenticated, after auditing `publication`, run the idempotent initial publisher:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\publish-initial.ps1
```

It verifies the authenticated account, creates an empty private repository only on a not-found result, checks canonical ownership/visibility, refuses any different existing remote history, pushes only the audited root branch, and verifies the advertised remote SHA. It never forces a push, configures Git globally, or prints credentials. If an existing repository or policy prevents the initial operation, inspect it instead of overriding the guard.

## Continuing development

Use a clean clone of the verified private remote for new GitHub development. Keep the original history and private data on the local machine; restore intended operational inputs separately if needed. In the clean clone use the regular branch/PR policy. In the preserved checkout, do **not** push local `main`; take new audited source changes into the clean clone as a reviewed patch or deliberately recreate them there. Verify test results in the publication tree, compare tracked paths and inspect every commit that would become reachable. Before each push confirm the intended owner, private visibility and current remote tip; after pushing compare the server's ref or PR merge result. A protected branch should be updated via its approved feature branch and PR workflow.
