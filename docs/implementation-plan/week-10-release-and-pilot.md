# Week 10 prompt — End-to-end acceptance and first release

## Prompt

Evaluate the first GitHub Cloud and Java/Maven pilot and make a separate model promotion decision. Use the [roadmap](roadmap.md), [acceptance matrix](../acceptance.md), [architecture](../architecture.md) and [operational objectives](../operations.md). Resolve in-scope defects and record the evidence run in authorized environments.

**API operations** — Exercise the existing API through the relevant release checks.

**Target directories** — `infra`, `docs/handoffs`.

### Build and verify

1. Enter staging acceptance after the reference build integration and active-set reporter are installed, the VM execution boundary is qualified, and both callback paths are tested. Start from a clean checkout and a fresh staging tenant. Run the full reference scenario through the API and React console, including enrollment, preview, activation, abstention, verified draft PR, maintainer merge, signed artifact, canary, full rollout, rollback, immutable evidence export, and offboarding.
2. Verify all pilot API operations and worker stages. Run the PostgreSQL, Playwright, JVM and integration suites plus staged permission revocation, duplicate events, credential rotation, recovery and isolation checks. Run the model suite for its independent release decision. Fix defects and rerun the affected suite and primary workflow.
3. Review the model scorecard against the frozen baseline. Document which operations passed their promotion gate. Confirm that the enabled bundle is signed and can roll back. Collect review minutes, accepted fixes, time to verified rollout, and cost per accepted change from the staging exercise or an authorized pilot.
4. Deliver versioned release artifacts, release notes, setup and adopter onboarding guides, operator handoff, compatibility notes, support contacts, and a demonstration script. Publish to an authorized release target after its gates pass. Record staging and production/pilot status separately with evidence for each.

### Acceptance

- A second engineer can reproduce setup, finish the reference scenario, and verify a signed report without local, undocumented configuration. A blocked environment or unavailable pilot is recorded with the exact remaining verification step.
- Every accepted GitHub draft, patch result, production claim and audit export is traceable to a pinned input and review or evidentiary record. Completed tests, metrics, and release status are backed by observed results.
- Record **Pilot Gate** and **Model Promotion Gate** decisions independently. The deterministic pilot requires the workflow, evidence, reviewer control, isolation and recovery gates. A family earns promotion when independent evaluation and staging demonstrate a benefit and preserve editing constraints. A family may stay in shadow while the deterministic pilot runs.

### Final handoff

Provide the release identifier and artifacts, run instructions, evidence index, environment status, pilot measurements, model status by family, and each open gate with its owner and next measurement.
