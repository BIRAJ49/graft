# Week 6 prompt — Draft pull requests and maintainer review

## Prompt

Connect verified Graft attempts to GitHub draft PRs and maintainer review. Use the [publication recovery design](../workflow.md), [GitHub and API protocols](../protocols.md), and [acceptance scenario](../acceptance.md). Keep developer tests local and use a dedicated authorized staging installation to verify real writes.

**API operations** — `recordDecision`, `listPrHeadVerifications`

**Target directories** — `services/worker`, `adapters`, `apps/console`.

### Build

1. Implement the publication broker with repository-scoped credentials. Record the stable PR intent, immutable attempt, tested tree and deterministic branch name before writing. Recheck base, grants, policy, engine approval and current writer epoch. Advance app-owned heads only with a provider-enforced expected head. Serialize by repo/base-branch publication lane. Pace each repo/team, and supersede and rerun stale attempts when required inputs change.
2. Publish a draft PR with the seed reference, target modules, reviewable diff, model or rule provenance, and tested SHA. Use GitHub reads to reconcile after partial success or timeout. Stop for review when the branch contains a maintainer edit or differs from the recorded intent.
3. Reconcile signed PR and check events with current provider state. Verify required checks against their trusted origin and exact PR-head or merge-group SHA as appropriate. Persist each head and checked SHA independently of the immutable patch attempt. Verify the actual merge source separately for squash and merge queue merges. Keep GitHub review and branch protections authoritative.
4. Implement review decisions and per-head verification reads. Bind open-draft decisions to the expected head and require passing verification for acceptance. Add an abandonment path for intents that reconcile to no provider PR. If an open draft must be replaced, preserve its evidence and wait for confirmed closure before creating a successor. Surface review and verification history in the UI.

Use the deterministic engine for this milestone. With training consent, record structured maintainer-correction features from the app-published tree and later reviewed head. Keep the edit attribution and review outcome for Week 8. Retain and show site-level abstentions on any policy-authorized partial draft. An abstention-only plan creates a review item.

### Acceptance

- An applicable fixture produces one draft PR through a remote-write retry. A relevant moving base supersedes the attempt. A maintainer edit retains the same PR ID, appends a verification for the new head, and preserves the original verification and edit plan.
- A canceled intent with no remote PR releases its reservation. An open draft reserves the target until confirmed closed, after which a successor gets a separate identity.
- A missing or stale required check cannot verify a new head. A merge is credited only when the final source contains the approved change. A revoked installation stops further writes.
- The recorded-provider harness reproduces these cases. Run the real PR, edit, check and merge flow in authorized staging and log the resulting evidence or the specific missing environment dependency.

### Handoff

Record the GitHub App permissions, reconciliation scenarios, checked trees and merge evidence shape. Give [Week 7](week-07-deployment-evidence.md) one retestable merged fixture and its source revision.
