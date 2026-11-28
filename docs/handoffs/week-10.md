# Week 10 release and pilot acceptance

## Reproduce the implementation checks

From a clean checkout with Python 3.12 and Node 24, install the locked API and console dependencies. Run the local check.

```sh
uv sync --locked
npm ci --prefix apps/console
make verify-release-local PYTHON=.venv/bin/python
```

This command verifies the OpenAPI bundle and manifests, builds and tests the console, trains the fictional binding dataset, and exercises the offline Python suite. Database-backed tests require a separately migrated disposable PostgreSQL cell. The recorded end-to-end test exercises a signed attestation and serving observations through canary, fixed coverage, rollback, reopening, and unchanged export bytes. Use the [GitHub workflow](../../.github/workflows/verify-spec.yml) for its fixture configuration and the [directory checks](../contracts/directory-ops-cases.sql) for recovery and fencing assertions.

Run the existing Maven, Playwright and PostgreSQL acceptance suites in a disposable environment. Run `terraform -chdir=infra/cell validate` after initializing the provider. Use container digest references in the staging deployment.

## Staging evidence to collect

| Step | Record |
| --- | --- |
| Identity and GitHub | Installation identity, scoped inventory, duplicate webhook behavior, and access revocation |
| Campaign and exact merge | Pinned seed and target revisions, approval, verified draft, reviewer edits, and actual merge-source evidence |
| Build and deployment | Trusted builder identity, OCI digest and resolved dependencies, active serving sets through canary, full rollout and rollback |
| Immutable evidence | Snapshot digest and ID, key ID, independent DSSE verification and live campaign reopening after invalidated coverage |
| Operations | Ingress and egress controls, disposable VM evidence, queue age and throughput, restore and writer fencing, tombstones and ordered purge |
| Pilot metrics | Accepted changes, reviewer time, time to trusted coverage, false fixed claims, p95 intake latency and cost per accepted change |

Store one evidence index per run, with the Git revision, environment, immutable image digests, database migration heads, timestamp, test output and operator. Keep customer evidence in the authorized artifact store.

## Release decisions

| Gate | Decision | Required evidence |
| --- | --- | --- |
| Deterministic pilot | Pending staging qualification | Qualified GitHub writer, package broker, isolated runner, artifact and serving adapters, permitted live environment, restore/load verification and end-to-end tenant purge |
| Learned ranker promotion | Shadow only | Independent licensed or consented held-out corpus, measured reviewer benefit at the same budget, zero unresolved critical semantic violations and staged withdrawal/recovery |
| Source publication | Maintained independently of pilot qualification | Repository commits, reviewed changes, reproducible setup and evidence for the checks that ran |

See [release and operations criteria](../acceptance.md), the [cell handoff](week-09.md), and [shadow and export commands](week-08.md). Record the first releasable revision and image digests after staging passes.
