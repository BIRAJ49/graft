# Week 6 handoff — draft pull requests and maintainer review

## Delivered

- Recorded publication broker with immutable intent, deterministic branch and PR identity, checked candidate tree, expected head/base/epoch, current grants/policy/engine approval, lane serialization and repo/team draft caps.
- Durable recorded provider (SQLite) models independent remote writes, lost responses, edits, checks, merge groups, closure and squash merge. Reconcile before retry; signed webhooks are hints, not authoritative check results.
- Head-specific trusted-origin check evaluation and append-only observations; separate merge-result verification and source archive. A maintainer decision names the reviewed head; it does not bypass GitHub review or merge controls.
- Cancel an unpublished intent, hold the reservation for an open draft until confirmed closure, and create a new attempt for replacement. A moved base supersedes the old attempt; the successor requires review/new verification.
- Decision endpoint and paginated PR verification history; attempt metadata includes recent decisions and publication block reason. Target-only maintainers can review their repository without receiving seed artifacts. Consent-gated correction metadata stores structured features rather than raw source.
- Console review panel, migration revisions 0008–0010, generated API types and Week 6 CI gate.
- The recorded provider snapshots the PR, ref, merge group, and check results together. The console enables acceptance using the latest reconciled check context and keeps prior runs in history. CloudWard can read the scoped [publication summary](../cloudward-integration.md) for a mapped workload.

## Local acceptance (2026-11-28)

- Python: 36 passed (including Week 6 recorded provider scenarios).
- Contract verification, generated TypeScript, production console build and six Vitest tests passed.
- Four existing Chromium scenarios passed in the combined run. The new target-only maintainer browser test initially hit a sign-in/navigation race; after awaiting successful sign-in, its focused rerun passed. Screenshot: `apps/console/test-results/week6-merged-review.png`.
- Fresh offline Maven verification and recorded publication/merge gate produced the persisted proof below. The combined make gate exceeded the remote terminal time window and overlapping retries were stopped; the individual results are verified, not a claimed clean uninterrupted combined run.
- GitHub-hosted CI was configured, not executed remotely.

## Reproduce

Use the existing Week 5 enrolled Maven/JDK evidence, separate API, worker, approver and ingress credentials, and an additional dedicated publisher login with only the `graft_publisher` role. Keep the API and publisher logins separate. Migrate the disposable cell database through `0010_observed_pr_checks` and apply the directory migrations independently. Reconcile existing recorded PRs to populate their current check snapshots. Local acceptance used `graft_week6` and `graft_week6_directory`.

Set `GRAFT_ENVIRONMENT=development`, `GRAFT_GITHUB_MODE=recorded`, `GRAFT_IDENTITY_MODE=development`, `GRAFT_PUBLISHER_DATABASE_URL`, `GRAFT_GITHUB_INGRESS_DATABASE_URL`, and the existing Week 5 database, session, webhook and evidence variables. Use a dedicated evidence directory for each disposable cell.

```sh
make week6-gate PYTHON=.venv/bin/python \
  EVIDENCE="$GRAFT_EVIDENCE_DIRECTORY" MAVEN="$MAVEN" JAVA="$JAVA"
```

The individual publication gate is `python -m services.worker.publication_gate --output "$GRAFT_EVIDENCE_DIRECTORY" --maven "$MAVEN" --java "$JAVA"`. For CLI scheduling and poll/reconciliation options, see `python -m services.worker.publication --help`. The provider fixture DB is stored in the evidence directory; treat it as local-only and retain it with the proof.

## Week 7 input

Proof: `.graft-evidence/week6/publication-demo.json` (content-addressed evidence stored in the same directory).

| Identity | Value |
| --- | --- |
| Campaign | 05f1f7ce-2a81-4167-a4c8-ec9118fd5aec |
| Repository | 102 (Orders) |
| Attempt | 1 |
| PR ID | 91187243-9f61-5c71-ae0f-76a82e43031e |
| Published SHA | 9aeb7f1637faad8428075db8674554793a65a0e5 |
| Maintainer-reviewed head | 91e7d9895e151a271254ca6193629fed230ceea4 |
| Merge-group SHA | 9ff2f1f43c718d010e4b4077280f77183f785b26 |
| Actual squash-merge SHA | 509f1baf888d19132053622a09429a060b42e9bf |
| Merge tree | 4e6b4ebdf77023e44ff51e56342a1d477758f114 |
| Source archive | sha256:292ce653d720f86ab9decb89e47ca8e30647467f0065e4a779f19dae6416b73d |
| Merge verification | sha256:d45c40865194f812b4d0c0fb13ef3ae1fff68d5ae5e4e40bf61671c1d49e78d8 |

The fixture is a merged-source input to artifact/deployment evidence, **not** proof that the patch is deployed or serving production traffic.

## Open qualification gates

- No live GitHub write adapter or authorized live staging installation was configured. Recorded-only admission remains enforced. Real installation tokens, conditional Git ref updates, draft PR creation and reconciliation must be implemented/qualified against a dedicated staging repository with least privilege (metadata read, contents and pull requests read/write, checks read, and actions read if required), verified webhook subscriptions, and intact branch protection. No automatic merges.
- Changed executable source needs a fresh qualified build. Local head/merge verification conservatively accepts only the known candidate source with permitted README differences and simulated trusted check evidence. Arbitrary changed-base successors require new verification, not automatic reapplication of the old patch. Partial publication remains unqualified and fails closed.
- Consent-gated correction feature path is implemented; separate opt-in training qualification remains open.
- Week 2/4/5 independent staging, VM and package broker qualification remain open. No live customer code or production credentials were used.
