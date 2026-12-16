# Remote consumer bootstrap and update

Standard 1.1.1 fixes the managed source workflow: full Git history, official
Gitleaks 8.30.1 with the reviewed archive digest, a native Git connectivity check,
and a scan of all history
reachable from HEAD. It includes orphan roots and both sides of merges, without
constructing a nonexistent root-parent range. Scan errors and findings fail CI.
New scaffolds use this workflow. The exact stock 1.1.0 workflow remains accepted
by its manager-owned digest, so this patch does not silently reject existing
consumers. Update Consumer Standard/CLI update can upgrade that known stock
file; modified workflows still require review and are never trusted by a
consumer-provided fingerprint. Independent native bundle scanning, approval,
resource checks and deployment gates remain mandatory for both versions.

The manual **Bootstrap Consumer** and **Update Consumer Standard** workflows default to plan (`apply=false`). Both reuse the same generator and checks as the offline CLI. No deployment, resource grant, issue, data operation or merge is created by a plan. The update plan reads an authorized source checkout and lists only managed paths; it is not runtime certification.

Apply requires explicit administrator dispatch on current protected main, both the original and rerun actor verified, and the matching GitHub Environment. Configure separate Apps and environments `consumer-bootstrap` and `consumer-update` with `CONSUMER_APP_CLIENT_ID` and `CONSUMER_APP_PRIVATE_KEY`. Optional bootstrap variable `CONSUMER_ORG` defaults to the manager account. Bootstrap uses the supported private-repository creation endpoint for the owner type, then verified App commits and additive branch rules; never overwrite an unrelated repository. Its installation must exclude the manager; do not install an all-repositories write App on the manager account. If plan constraints or the GitHub subscription prevent isolated creation, use a separately controlled consumer account/organization or manual private repository onboarding. Update tokens are narrowed to the exact registered repo; it proposes a PR, never merges. Do not copy owner tokens to consumers.

The owner approved a ruleset exception for two private organization repositories,
`PedroMglo-Labs/home-core` (`home-core`) and
`PedroMglo-Labs/knowledge-base` (`knowledge-base`). The protected Manager
policy binds each project ID to exactly its repository. After validating both
signed App branches and their managed trees, the workflow reports
`rulesets: UNAVAILABLE_GITHUB_PLAN` only when the rulesets API confirms this
subscription limitation. Successful ruleset reads follow the ordinary
protection path. Authorization failures, an unknown API response, or a ruleset
conflict still fail the run. The exception records that native rulesets are
unavailable. Registration and subsequent deployment approval retain their own
checks and authority.

A failed creation before the verified seed is intentionally not automatically resumed: verify ownership and creation history and resolve the empty repository administratively. For verified partial seeds and exact branches, retry is idempotent. Unknown branches, unverified commits, altered files or existing rulesets that differ are blockers. Registration, source read identity, environment policies and deployment remain separate administrator operations. No actual App installation or remote repository creation is demonstrated by the mock tests; an isolated end-to-end acceptance run is required before marking #76 complete.

New remote bootstrap uses the same optional consumer harness defaults as a new CLI init. Existing registered consumers only receive it when `include_harness=true` is selected or when the local harness marker already exists; update remains a plan by default and apply only proposes a PR. It never activates hooks or changes resource contracts. The deployed consumer standard remains independent of this optional tooling.

When a personal-account installation cannot create repositories, an authorized administrator can prepare a new private repository locally. Initialize `main` with exactly the generated README and sign a follow-up commit with the `OWNER_PREPARATION` README suffix and commit message `Consumer <repository-id> / <project-id> / seed <standard-version>`. Install the bootstrap App on that repository and dispatch with the signed `prepared_seed` SHA. The workflow scopes the token to that repository and validates the verified administrator signature, parent tree and current README before publishing the standard. The owner's credential stays local.
