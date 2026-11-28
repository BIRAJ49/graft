# Week 2 handoff — Maven patch transfer and local evidence

**Status.** Local synthetic acceptance is available. The independent Maven and live staging gates remain open.

## Implemented

- The bounded OpenRewrite worker resolves the generated multi-module Maven reactor (parent property, imported BOM, active `ci` profile, unrelated sibling receiver), extracts a reviewed rename and abstains on an ambiguous argument or incomplete dependency/type attribution. The rule is fixture-specific; arbitrary Java migrations are not supported.
- Explicit enrollment creates separately resolved old, fixed and Java-worker Maven cache archives. Archive and installed toolchain tree SHA-256 digests are checked before replay. The synthetic native JDK tree digest occupies the profile's JDK field only for this development fixture; it is **not** an OCI image identity. Maven builds run offline, with explicit mirror settings and independently unpacked caches. Native execution is not a qualified network-isolated VM.
- Canonical, schema-validated index, edit-plan, resolved-dependency, validation, seed-selection, scope, criteria, package-policy, profile and bundle manifests are written by digest. Semantic verification reports omit non-deterministic Maven timings. Candidate Git tree identities and the actual JARs and runtime client JARs are retained. Cache inventories include the prepared tool/plugin artifacts, not just runtime dependencies.
- The separate development approver signs fixture evaluator and baseline bundle manifests. The local worker claims a revision-pinned job atomically, renews its lease, checks the lease and draft revision at publication, recovers expired leases and applies bounded retry/backoff. Publication persists the ready preview and evidence refs atomically. An approval generated in this flow is not a production builder or evaluator approval.
- All five Week 2 registry/criteria routes are implemented. The demo registers the actual local profile as repository default, keeps the previously mapped workload's frozen profile intact and leaves serving coverage unknown. The existing SQL reference migrations are unchanged; `0002_registry` adds manifest columns.
- The local staging-proof fixture builds digest-addressed single-layer OCI manifests from actual packaged Maven artifacts. It verifies descriptor digests, package and runtime library bytes, and synthetic EndpointSlice/Pod observations. It is deliberately not a runnable image or a live Kubernetes rollout.
- The corpus inventory distinguishes generated fixture-only migrations and lookalikes from independent reviewed data. No independent examples have been approved, and no fixture is represented as independent training data.

## Reproduction

Use Python 3.12, PostgreSQL 18, a current JDK 21 patch release, and Maven 3.10.2. Follow the Week 1 bootstrap instructions with two **disposable** databases and three separate, limited logins. Give the worker login `graft_worker` and the approver login `graft_approver` after migrations. Give the API login `graft_command`.

Maven and the JVM receive only the environment needed for the generated fixtures. Offline Maven builds still execute on the host, so use this path exclusively for Graft's generated sources. The version 2 enrollment lock includes the Java worker POM and dependency plugin pins. Use a fresh evidence directory after upgrading the toolchain or changing those pins. The current API database also needs the `0003_preview_status` migration.

Set `GRAFT_ENVIRONMENT=development`, `GRAFT_TEST_DATABASE_URL` (API), `GRAFT_WORKER_DATABASE_URL` and `GRAFT_APPROVER_DATABASE_URL` to those role URLs. Set `MAVEN` and `JAVA` to the absolute paths of the unpacked Maven and JDK executables.

First enrollment (network access to Maven Central for generated fixture dependencies only; use a new evidence directory for re-enrollment):

```sh
make week2-enroll PYTHON=.venv/bin/python EVIDENCE=.graft-evidence/week2-current \
  MAVEN="$MAVEN" JAVA="$JAVA"
```

Then run the complete local demo, two identical replays, packaged artifact/serving fixture, Java tests, registry operations, API job processing and Python tests:

```sh
make week2-gate PYTHON=.venv/bin/python EVIDENCE=.graft-evidence/week2-current \
  MAVEN="$MAVEN" JAVA="$JAVA"
```

Pass the same evidence directory to both make targets and use its absolute path in the console setup. The `.graft-evidence` directory is gitignored. `lock.json` records enrolled toolchain and cache pins. `result.json` is the replay, `demo.json` the API preview, `staging-fixture.json` the local OCI and serving proof, and `corpus-inventory.json` the dataset inventory. Digest references resolve to files named by the hex SHA-256 without the prefix. Preserve the lock and evidence together when transferring the fixture result.

A standalone queued job can be processed with:

```sh
.venv/bin/python -m services.worker.preview --campaign <draft-uuid> \
  --output .graft-evidence/week2-current --maven "$MAVEN" --java "$JAVA"
```

The draft must select the two actual reviewed paths (`pom.xml` and `billing/src/main/java/example/service/Calls.java`), enrolled profile and approved baseline bundle from the gate. The Week 1 placeholder `billing/pom.xml` alone does not establish the reviewed edit and is rejected.

## Initial verification — 2026-11-27

| Command or scenario | Observed result |
| --- | --- |
| `make week2-gate` | Passed: 10 Python tests, Java tests invoked offline, 58 API operations and 15 manifest fixture pairs checked. |
| Orders | Base passed, dependency-only failed with missing `forTenant`, transferred edit passed; sibling lookalike unchanged. |
| Search | `needs_review` / `ambiguous_binding`. |
| Reporting | `already_fixed` / positive typed replacement and passing package build. |
| Archive | `needs_review` / `unresolved_dependency`; synthetic coverage gap intentionally not resolved. |
| Reproducibility | Two pinned replays returned exactly equal results (manifest refs, diff, packaged JAR digests). |
| API job | Four-target preview ready, stale revision rejected, duplicate claim rejected, expired lease reclaimed, stale lease publication rejected. |
| Local static OCI/serving fixture | Old pending, mixed/terminating old partial, fixed rollout fixed, watch loss unknown, relist fixed, rollback regressed, stale package unknown. No live coverage credited. |

Observed on native macOS arm64 with Zulu JDK 21.0.6, Apache Maven 3.9.11 and PostgreSQL 18.3.

- Campaign: `e1f5855d-3d20-412e-9da1-f2f748c737bc`
- Preview: `sha256:7d86293de289a26f7d610b77ee0b0fffcd917bdd9816e9c0b4e799557e9d4b6b`
- Build profile: `sha256:ae73021100b78b5793cba99983bf1b9e419daf20b0d36d149ac37f2575bb2317`
- Seed evidence: `sha256:486b8198941f1876f2f6ae81edcf2417c9e4860d1935efd2bbd1c310bffa31f2`
- Baseline: `sha256:b45abdc73ef14c162ba5c2de236eb5665faa3468d38909936ff42b55a42188c6`
- Evaluator: `sha256:df36db438c0c98ca47f8e4edeebaa10cb56eeaa7e6eeb07ede5acc9b5581f0af`
- Corpus inventory: `sha256:4c6f77682acc214a8a028465818cf5d39ed55ab56acf51fc6f93463d34234f78`

After hardening, Maven 3.10.2 and Temurin 21.0.13.1 produced two identical fixture replays and published the preview. The full 17-test API and worker suite also passed on PostgreSQL 18.7 using that replay. The PostgreSQL schema and directory specifications passed on fresh 18.7 databases.

## Open pilot gates

| Gate | Missing evidence | Next check |
| --- | --- | --- |
| Independent real Maven replay | Approved or licensed historical seed and independent target, pinned commits, qualified disposable VM, actual Maven build profile and approved checks. | Validate rights; implement the migration rule if outside the current bounded catalog; record base, version-only, transferred and independent reviewed diff evidence. Do not run customer code on this native host. |
| Live staging Maven-to-OCI-to-serving | Docker daemon unavailable; no approved registry, staging cluster/namespace, builder identity or platform mapping configured. Static fixture proof is not staging. | Use an authorized runnable image and verified packaged output; sign the actual platform subject; collect real EndpointSlices and container image IDs for old, canary, full rollout, rollback, watch loss/relist and stale-package cases. Verify the actual runtime dependencies and proof chain. |
| Independent corpus | No rights-verified independent review pairs supplied. | Populate the independent inventory with repository, rights reference, before/after SHAs, target review evidence, family and lookalikes. |
| Production worker | Native development-only command; no qualified isolation, generalized resolver, durable service scheduler, production artifact store or live observer. | Keep out of production; qualify the runner and serving protocol. Activation is still later orchestration scope. |
| Maven plugin advisories | The synthetic build caches include flagged versions of Commons BeanUtils and Plexus Utils through Maven plugins. | Resolve the plugin dependency advisories before admitting external builds. Re-scan the pilot runner and record the resolved dependency inventory. [Commons BeanUtils advisory](https://github.com/advisories/GHSA-wxr5-93ph-8wr9), [Plexus Utils advisory](https://github.com/advisories/GHSA-6fmv-xxpf-w3cw). |

The Week 2 synthetic gate can now be reproduced; the external gates cannot be declared passed until the independent project and staging evidence exist.
