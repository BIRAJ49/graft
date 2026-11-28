# Graft

Graft helps platform and product security teams roll out a reviewed security update across services. It uses one approved dependency upgrade as an example, finds related code in other repositories, prepares reviewable changes, and tracks each fix through deployment.

**Project stage** — Graft implements the campaign API, recorded Maven verification and publication, signed rollout reporting, evidence exports, a self-hosted shadow ranker, and directory fencing. The pilot still requires a qualified live builder, publisher, runner, reporter, and verified recovery and purge procedures.

## Run the campaign API locally

With Docker Compose running, start the PostgreSQL databases, apply migrations, and seed the fictional organization.

```sh
docker compose up --build --wait
docker compose exec api python -m services.api.demo
```

The API listens on `http://127.0.0.1:8000`. The demo signs in as the fixture owner, creates a draft, and prints its persisted ID, policy digest, target profile and workload status. Run the demo again to create another draft. `GET /healthz` checks database readiness. Each local draft stays pending until a preview worker resolves it.

The development sign-in route is `POST /dev/session`. Use `owner`, `maintainer`, `viewer`, `admin`, or `other-owner` as the fixture. Browser commands use the session cookie, the returned `csrf_token` in `X-CSRF-Token`, and a new `Idempotency-Key` for each logical command. Keep the key when retrying the same command. Admin writes require a recent session.

Use the [Week 1 handoff](docs/handoffs/week-01.md) for fixture identities, native PostgreSQL setup, test commands, and the Week 2 input.

## Start with the pilot

The pilot milestone pairs an authorized real Java/Maven edit transfer with a staging run from packaged Maven output to verified serving digests and rollback. The fixture in [Acceptance](docs/acceptance.md#reference-scenario) follows the same campaign through each milestone. Run the local [specification checks](docs/acceptance.md#reproducing-the-specification-checks) to verify the contracts and relational behavior.

## CloudWard integration

CloudWard's **Deployments → Patch rollouts** view combines Graft's patch coverage with workload readiness and incident history. The private API scopes each read to one registered Graft workload and checks the mapped user's current tenant membership and repository grant. See the [CloudWard connector guide](docs/cloudward-integration.md) for configuration, the response contract, and verification.

## Read the design

| Document | What it answers |
| --- | --- |
| [Production architecture](docs/architecture.md) | System boundaries, regional cells, component ownership and design decisions |
| [System diagram](docs/system.svg) | How GitHub, Graft, isolated workers, and the customer's deployment system interact |
| [Campaign workflow](docs/workflow.md) | How one reviewed fix moves from a seed PR to verified running artifacts |
| [Build and serving evidence](docs/build-and-rollout.md) | Candidate cache identity, Maven-to-OCI proof and Kubernetes serving sets |
| [CloudWard connector](docs/cloudward-integration.md) | Delegated reads, workload identity, coverage status, and staging acceptance |
| [Machine learning design](docs/model.md) | How training examples are built, how a reviewed edit transfers, when the model abstains, and how to measure improvement |
| [Runtime protocols](docs/protocols.md) | API, durable jobs, authorization, concurrency and evidence semantics |
| [Public API](docs/contracts/openapi.yaml) and [worker messages](docs/contracts/work-message.schema.json) | Versioned contracts for the console, reporters, integration gateway and isolated workers |
| [Core SQL](docs/schema.sql) and [production SQL](docs/production.sql) | Tenant isolation, sealed scope, model approvals, workload coverage, evidence snapshots and usage accounting |
| [Runtime grants](docs/runtime-grants.sql) and [directory schema](docs/directory.sql) | Service-role permissions and recovery authority outside the cell database |
| [Security and operations](docs/operations.md) | Trust boundaries, capacity, cost, service objectives, failover and retention |
| [Acceptance and release](docs/acceptance.md) | End-to-end reference case, runnable database checks and implementation gates |
| [Ten-week implementation roadmap](docs/implementation-plan/roadmap.md) | Weekly prompts, API and data ownership, and separate pilot and model promotion gates |

## First product

A platform engineer selects a merged GitHub pull request that upgrades a shared Java library and adapts its callers. Graft identifies other opted-in Maven repositories that use the affected library. A locally served model ranks relevant call sites and possible edits. A Java worker applies supported transformations and runs the configured build in isolation. A maintainer reviews each proposed pull request. Release evidence tells the campaign owner which workloads now run a verified fix.

The first pilot targets one GitHub organization, a recurring internal library upgrade, and a small set of services whose maintainers can evaluate the results. Its success measures are engineer review time, accepted changes, and elapsed time to patch the last in-scope production workload.

## Week 2 local Maven acceptance

The development-only Maven worker and preview integration can be exercised with
`make week2-enroll` once and `make week2-gate` thereafter using JDK 21, Maven 3.10.2, and separate API, worker and approver database logins. Existing Week 2 locks require enrollment in a fresh evidence directory. See the [Week 2 handoff](docs/handoffs/week-02.md) for setup, fixture evidence and open pilot gates.

## Week 3 React console

Run the Week 1 API in development mode against a seeded disposable database and configure the Week 2 evidence directory. Install console dependencies with `npm ci --prefix apps/console`, then start `make console-dev` and open http://127.0.0.1:5173. Use `make console-check` for generated API types, the production build, and Vitest. See the [Week 3 handoff](docs/handoffs/week-03.md) for complete setup, browser tests and open external gates.

## Week 5 local workflow

See [the Week 5 handoff](docs/handoffs/week-05.md) for activation, verification attempts, evidence and `make week5-gate`. The recorded fixture runner is development-only; production VM admission remains disabled pending qualification.

## Week 6 recorded publication

See the [Week 6 handoff](docs/handoffs/week-06.md) for draft PR publication, maintainer review, replay commands and the merged-source input to Week 7. Run `make week6-gate` with the dedicated limited publisher and ingress logins in recorded development mode. Live GitHub write qualification remains open.

## Rollout evidence, model and operations

- [Week 7](docs/handoffs/week-07.md) covers authenticated reporters, trusted builders, signed attestations, scoped assessments and coverage.
- [Week 8](docs/handoffs/week-08.md) covers signed exports, campaign closure and the self-hosted shadow ranker.
- [Week 9](docs/handoffs/week-09.md) covers the Kubernetes cell module, directory fencing, metrics, retention and offboarding.
- [Week 10](docs/handoffs/week-10.md) provides the release checks, evidence checklist and pilot and model qualification decisions.
