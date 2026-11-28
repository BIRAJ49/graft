# Acceptance, implementation sequence and release gates

## Reference scenario

Build a fixture organization with a reviewed seed and four dependent Java services. Billing adapts a changed client API in the seed PR. Orders uses the same typed call and has a mapped production workload and a second expected workload without a reporter. Search uses a wrapper with an ambiguous tenant context. Reporting already merged an equivalent change and still runs the previous artifact. Archive has a repository without workload inventory.

| Step | Expected observation |
| --- | --- |
| Install and preview | The owner sees all four target repos, each build profile, the missing Orders workload, and the Archive repository gap. An Orders-only maintainer sees an authorized campaign summary and Orders evidence. |
| Activate | The API seals the scope digest, records the evaluator and publishes work once. An old preview or conflicting idempotency key returns 409. |
| Propose | Orders receives a constrained edit. Search receives an abstention with a reason. Reporting can be assessed already fixed in source. Archive remains visible as a coverage gap. |
| Review | One draft PR appears even if the worker crashes after creation. A maintainer edit starts verification on the same PR for its new head. The original result remains readable. |
| Build | Reject review against a superseded head and checks from the wrong provider. Prove that the signed OCI subject contains the expected packaged Maven bytes and runtime dependency. A fixed checkout packaged with an old library stays unknown. |
| Canary | A receipt containing both old and new digests gives partial when both are assessed. Missing proof for either gives unknown. |
| Deploy | A full current receipt containing only the fixed digest gives fixed and records the milestone. A merge with no fresh receipt remains pending or unknown according to available evidence. |
| Roll back | A newer receipt with the old, confirmed-unpatched digest gives regressed. Exercise fast rollback, late proof, correction to a finalized assessment, and expiry of the raw fixed receipt. Live status uses the latest serving revision and trusted compact history. |
| Snapshot | Reconcile signed counts to the workload rows and disjoint gaps. Reject a second signing completion and verify the archived report after a future rollback. |
| Offboard | Revoke repo and reporter access, stop work, deny new exports, remove live data and record the backup expiry deadline. |

## Verification matrix

| Suite | Inputs | Release gate and owner |
| --- | --- | --- |
| Public contract | Valid and invalid API payloads, CSRF, expiry, conflicting keys, filtered cursors, revoked roles | API owner verifies status codes, redaction and unchanged response compatibility |
| Worker contract | Every stage, unsupported protocol version, mismatched stage payload, expired lease, wrong base, duplicate completion | Orchestration owner proves failures are explicit and stale outputs cannot publish |
| Relational model | Core schema, extension, non-owner tenant context, conflicting revisions, stale receipts and a revoked evaluator | Data owner runs the [executable coverage cases](contracts/coverage-cases.sql) on a clean and an upgraded database |
| Model | Held-out projects and upgrade families, false matches, ambiguous bindings, compiler and behavior checks | ML and product security owners approve the paired comparison, failure analysis and signed scorecard |
| Integration | Expired installation, dropped webhooks, 429, timeout after remote success, reordered check results, push to a moving base | Integration owner reconciles against a provider test installation with at most one PR per attempt |
| Execution isolation | Synthetic tenant canaries, quota exhaustion, unauthorized object and package reads, restricted egress | Security owner verifies isolation policy and disposal; failures disable publication for the affected runner profile |
| Rollout evidence | Wrong builder, conflicting digest, squash merge, empty/partial sets, handover, stale feed and rollback | Evidence owner confirms each workload state and validates an exported signature independently |
| Operations | Regional failover, restore with tombstones, exhausted queue, model withdrawal and tenant offboarding | SRE records recovery time, lost-data interval, duplicate remote writes, and deletion results |
| Commercial | Review hours, meaningful maintainer edits, calendar time to verified rollout, compute cost per accepted change | Product owner compares with the customer's previous comparable upgrade before expanding the rollout |

## Invariant traceability

| Invariant | Executable specification evidence | Live qualification |
| --- | --- | --- |
| GRAFT-01 | SQL summary and API response fixtures reject seed fields for a target-only maintainer. | Week 4 OIDC and grant revocation. |
| GRAFT-02, GRAFT-03 | SQL freezes scope and rejects a replacement engine. Worker contracts bind the candidate tree and staged manifest. | Week 2 real Maven replay and Week 5 worker replay. |
| GRAFT-04 | SQL rejects an accept decision for an older PR head. | Week 6 GitHub App timeout and concurrent head update. |
| GRAFT-05 | SQL covers history repair, receipt retention, retirement and trust withdrawal. | Week 2 staging serving-set replay and Week 7 adapter integration. |
| GRAFT-06 | Directory SQL rejects a stale writer epoch. | Week 9 restore, provider fencing and deletion drill. |
| GRAFT-07 | SQL rejects inconsistent counts, wrong-digest completion and signing rewrites. | Week 8 independent DSSE verification. |

## Reproducing the specification checks

From the project root, set `GRAFT_SPEC_DATABASE` to an empty disposable PostgreSQL database named `graft_arch_test` and `GRAFT_SPEC_DIRECTORY_DATABASE` to an empty disposable database named `graft_directory_test`. Use the test database owner with `CREATEROLE` and permission to use the fixture roles. The suite applies the cell schema, production extension and runtime grants to the first database and the directory schema to the second. Fixtures roll back their data. GitHub Actions runs the same checks on PostgreSQL 18 and generates client types from the published OpenAPI bundle.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r docs/contracts/requirements.txt
make verify-spec PYTHON=.venv/bin/python
```

Edit API domains under [OpenAPI sources](contracts/openapi/) and run `make bundle-api` with the same interpreter. The contract check verifies the generated bundle and positive and negative endpoint fixtures.

This repository ships a fresh reference schema. A database built from an earlier draft requires an explicit versioned migration and independently verified backfill for the new policy, profile, scope and evidence identities. Validate that upgrade in a clone before promotion.

## CloudWard integration acceptance

The [connector verification](cloudward-integration.md#verify-the-connector) covers assertion expiry, workload scope, and native repository grants. Live acceptance ties the registered workload to the exact serving digests and confirms that CloudWard readiness and Graft patch coverage both update during a canary and rollback.

## Implementation roadmap

Use the [ten-week roadmap](implementation-plan/roadmap.md) for sequencing and the independent pilot and model gates.
