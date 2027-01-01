# GitHub publication

Target: `Dysrup1or/career-discovery-engine`. The initial migration below targeted a private repository. The existing repository is now public; only explicitly authorized, audited source code, synthetic tests, and sanitized documentation or aggregate evidence belong there. Never infer visibility from a URL or authenticated access.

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

Use a clean clone of the audited lineage. Keep the preserved pre-audit checkout local and never push any reference that can reach that history. Do not rerun the initial private publisher on the public repository.

Before any explicitly authorized public update, verify canonical ownership, visibility, branch rules and remote tip. Review the intended tree and every newly reachable commit. Exclude raw vacancy captures, databases, private profiles, policies, Tracker data, qualification packages, sample keys, and credentials. Run the offline suite and demo. Use a normal fast-forward update or a feature branch and pull request if required; never force-push. Confirm the intended SHA from GitHub after publication.
