# Week 5 handoff — campaign workflow and verification

**Status:** recorded local workflow implemented and verified. Rootless container CI is configured but has not been executed; production VM and package broker qualification remain open. No customer source, real GitHub publication or deployment coverage is admitted.

## Delivered

- Eight API operations: changeCampaign, readAttempt, listAttempts, retryAttempt, getAttemptArtifact, listBundleApprovals, approveBundle and withdrawBundle.
- Revision-checked, idempotent activation seals the exact provider-pinned preview, policy, rule bundle and evaluator. Pause invalidates outstanding leases; resume allows dispatch; cancel invalidates preview and verification work. Retry supersedes the previous attempt.
- Migrations 0006 and 0007, tenant-scoped leases with recovery, bounded retries, deadlines and artifact/worker receipt persistence. Existing queue classes keep verification separate from evidence work; scheduler capacity reservation is not qualified.
- Versioned index/rank/verify/assess envelopes check input and output digests, tenant, campaign, attempt, lease, source and tool bindings. Offline fixture replay uses pinned dependencies and separate base and candidate caches. The control plane consumes the signed synthetic assessment without writing production coverage.
- React workflow actions, reasons, attempt history, artifact links, retry and bundle catalog. Separate release-operator identity and database role for signed approvals and withdrawal.
- Package route selection verifies group-segment prefixes and fails closed on missing private routes. No live private package credential broker is installed.
- CI includes a synthetic-only rootless Podman image gate with network disabled, read-only root filesystem, dropped capabilities, no host binds and disposable tmpfs. Networked enrollment is confined to trusted fixture image preparation. The container itself is not qualified for customer builds.

## Reproduce

Use the Week 4 local configuration, separate database roles and enrolled JDK/Maven toolchain. Apply the new migrations before running. Set GRAFT_EVIDENCE_DIRECTORY and GRAFT_PREVIEW_EVIDENCE_DIRECTORY to the same absolute evidence directory, and GRAFT_REPLAY_RESULT to its result.json. A fresh directory needs Week 2 enrollment and gate first.

```sh
make week5-gate PYTHON=.venv/bin/python EVIDENCE="$GRAFT_EVIDENCE_DIRECTORY" MAVEN="$MAVEN" JAVA="$JAVA"
```

To process verification work for an activated recorded campaign, use the worker CLI documented by:

```sh
.venv/bin/python -m services.worker.workflow --help
```

For the separate rootless CI fixture check (requires rootless Podman):

```sh
podman build --file services/worker/Containerfile.fixture --tag graft-fixture:ci .
podman run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:rw,exec,nosuid,nodev,size=2g graft-fixture:ci
```

Release operator configuration: GRAFT_RELEASE_OPERATOR_DATABASE_URL, GRAFT_RELEASE_OPERATOR_ISSUER, GRAFT_RELEASE_OPERATOR_AUDIENCE, GRAFT_RELEASE_OPERATOR_JWKS, GRAFT_RELEASE_OPERATOR_BINDINGS and GRAFT_RELEASE_SIGNING_KEYS. Use separately provisioned operator identities and trusted public signing keys. The local scorecard and operator fixtures are not release authorization for production.

## Observed evidence (2026-11-27)

- Python: 29 passed (including five Week 5 tests). The older Week 1 test now uses a fresh idempotency key when switching from create to activation, retaining the global idempotency guarantee.
- Contract verification, generated TypeScript types, frontend build and 6 Vitest tests passed.
- Focused Week 5 Playwright test passed: owner opens verified attempt, downloads validation JSON, pauses and resumes. Previous browser scenarios were not rerun in this Week 5 session.
- Native offline workflow demo: campaign e260d773-586b-45ee-a905-557880711329, three completed attempts. Orders ready (scope complete), Search needs_review (ambiguous_binding), Archive needs_review (unresolved_dependency), Reporting already_fixed (no attempt).
- Evidence: .graft-evidence/week5/workflow-demo.json; validation sha256:d8cb067b11fe085ffa5bd020fdf79f6c9b584c462c3afa2fbb86a03ab98a42d1; synthetic assessment sha256:cf170d35386c12f6668433167e569f6af5f46ad07f1c1aea1f042e4e264c6918.
- Demo predates the final workflow receipt migration. The subsequent local API/worker regression verifies persistence under that migration. Future workflow gates export the three receipt digests as well.
- Browser screenshot: apps/console/test-results/week5-verified-attempt.png.
- Native protocol exercise for the container smoke harness passed using previously verified fixture replay outputs. The full container build/run and hosted CI have not run (no available local container daemon or Podman).

## Week 6 inputs and remaining boundaries

The verification worker records invalid jobs as dead and continues scanning the queue. Attempt reads and downloads recheck that the viewer can access both enabled source repositories. CloudWard can read the state and scope completeness of the current authorized target attempt through the [private connector](../cloudward-integration.md#private-http-contract).

Use the Orders ready attempt, edit plan, verified diff and candidate validation artifact as the synthetic pull request inputs. Recheck current authorization, approval and source revision before any publication; no live write provider exists in Week 5. Campaign closure is deliberately deferred until deployment evidence.

Production admission fails closed, including VM admission without a qualified backend. The native worker reconstructs only known synthetic fixture sources and wraps the offline replay in validated stage envelopes, rather than executing arbitrary source archives or independent remote stages. The local object store, signed fixture proofs and package route checks do not qualify a production runner, remote capability transport, private package broker or live evidence scheduler. Week 2 independent Maven and staging gates and Week 4 live identity/GitHub gates also remain open.
