# Week 5 prompt — Campaign orchestration and isolated verification

## Prompt

Turn the Week 2 baseline and Week 4 source adapter into a durable workflow. Read the [private worker contract](../contracts/work-message.schema.json), [runtime protocols](../protocols.md), and [execution security design](../operations.md). Validate the runner interface with synthetic fixtures. Qualify the pilot VM driver and package broker in this milestone before admitting customer builds. Start provisioning work during the Week 1 staging preflight.

**API operations** — `changeCampaign`, `readAttempt`, `listAttempts`, `retryAttempt`, `getAttemptArtifact`, `listBundleApprovals`, `approveBundle`, `withdrawBundle`

**Target directories** — `services/worker`, `services/java-worker`, `domain`.

### Build

1. Implement activate, pause, resume and cancel with expected revisions. Activation seals the exact preview manifest and approved evaluator after checking grants and limits. Allow cancellation of unresolved drafts and invalidate pending preview jobs. Update the UI with state changes and reasons.
2. Allocate one current attempt per target and pin the signed `rule_baseline` bundle, policy and tool. Lease tasks with PostgreSQL row locks. Use queue classes, priority and deadlines, deterministic keys, bounded retries and stale-result checks. Reserve evidence capacity.
3. Define the runner interface for `index`, `verify` and `assess`. Exercise it with synthetic fixtures in CI using an ephemeral rootless container, a read-only root filesystem, no host mounts and network disabled. Implement the versioned `rank` envelope. Stage verified dependencies before each offline worker job. Bind verification to the cache manifest and bind assessment to the attested source, artifact, module, criteria and evaluator. Restrict production runner admission to the qualified VM backend. Exercise private package routing, separate candidate caches, and disposal.
4. Verify approved file scope and typed bindings. Save candidate verification separately from the base build, source indexes and sanitized failure reports in the attempt artifact registry. Return explicit scope completeness and per-site abstentions. Implement attempt detail, history, retry and artifact reads.

5. Implement the tenant bundle catalog and the release-operator approve and withdraw commands. Verify signature and scorecard and pin the selected engine and evaluator independently of tenant settings.

### Acceptance

- Activating the preview enqueues one attempt per eligible repository. A repeated command creates no duplicate work. A stale preview returns 409 and an expired lease's late output is discarded.
- The fixture builds successfully through the worker protocol. Failed builds, unsupported operations and unavailable dependencies show specific outcomes. Pausing or canceling stops further dispatch for the affected campaign.
- Cross-tenant artifact access fails and output manifests bind pinned inputs. Demonstrate that the fixture runner produces an assessment and the control plane consumes its result. Include a test that production admission rejects the fixture backend.

### Handoff

Provide replay commands, sanitized diagnostics and a rule-verified attempt for [Week 6](week-06-pull-requests.md). Keep the ranker interface ready for independent Week 8 work.
