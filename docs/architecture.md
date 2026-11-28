# Graft production architecture

Graft turns a security update approved in one repository into reviewed changes in other services and evidence of what is running in production. A campaign owner approves the example and scope, a trained model identifies transferable edits, and maintainers approve the resulting pull requests. The product's unit of success is an in-scope workload running a verified artifact. The pilot uses deterministic edits. ML promotion has a separate gate.

This specification covers a multi-tenant product from enrollment through deletion, including routine operation, model release, outage recovery and acceptance tests. GitHub Cloud, Maven and Java form the first supported integration. The same design serves a shared regional installation or a dedicated customer cell. GitLab, Gradle and other languages enter through the adapter qualification process below. All capacity figures and SLOs are design targets.

## Architecture set

| Engineering decision | Authoritative artifact |
| --- | --- |
| Implementation order and release gates | [Canonical ten-week roadmap](implementation-plan/roadmap.md) |
| Components, product boundaries, topology and extension points | This document and the [system diagram](system.svg) |
| Campaign flow, Maven resolution, attempt lifecycle and operational edge cases | [Campaign and integration workflow](workflow.md) |
| Learning objective, training labels, evaluation, deployment and rollback of weights | [Model architecture](model.md) |
| Exact build inputs, artifact packaging provenance and serving-set collection | [Build and serving evidence](build-and-rollout.md) |
| CloudWard's read of a workload's patch coverage | [CloudWard connector](cloudward-integration.md) |
| Roles, API semantics, background jobs, evidence rules and compatibility | [Protocol and data design](protocols.md), [OpenAPI 3.1 contract](contracts/openapi.yaml), [worker message schema](contracts/work-message.schema.json) |
| Database identities and invariants, frozen scope, evidence snapshots and metering | [Core schema](schema.sql), [production extension](production.sql) and [runtime grants](runtime-grants.sql) |
| Writer epoch and tenant deletion authority | [Separate directory schema](directory.sql) and [operating procedure](operations.md#data-lifecycle-and-rollout) |
| Trust boundaries, infrastructure, capacity, availability, costs, retention and incident response | [Security and operations](operations.md) |
| Component tests, deployment gates and an end-to-end acceptance scenario | [Acceptance and release](acceptance.md) |
| Decisions and their failure scenarios | [Decision records](decisions.md) |

## Product behavior and invariants

1. **GRAFT-01. Scoped access.** Resolve the tenant before accessing source or evidence. A target-only maintainer sees a filtered campaign summary.
2. **GRAFT-02. Sealed scope.** Seal the approved seed, policy, engine, targets, required checks and expected workload inventory. Changes to sealed inputs create a successor campaign. Preserve the original denominator.
3. **GRAFT-03. Pinned verification.** Bind each proposal to its base, edit plan, engine, toolchain and verified build tree. Only deterministic, allowlisted operations alter source.
4. **GRAFT-04. Exact review identity.** Maintainers control merge. Bind review and check evidence to the precise PR head, merge result or verified image it describes.
5. **GRAFT-05. Verifiable coverage.** Derive current status from the complete serving set, trusted packaged artifact evidence and sealed criteria. Re-evaluate historical qualification when proof changes.
6. **GRAFT-06. Replay and fencing.** Deduplicate commands and remote intent. Bind worker outputs to leases and fence publication through the independent routing directory.
7. **GRAFT-07. Immutable signed exports.** Reconcile counts against sealed scope. Complete signing once for the captured bytes and retain the snapshot identity.

## System and deployment boundaries

![Graft logical system and execution boundaries](system.svg)

The logical diagram shows a single tenant's path. A **cell** is a complete regional deployment with its own database, object store, encryption keys, queues and execution capacity. A tenant has one active writer cell. A shared cell hosts multiple tenants under the isolation policy. A dedicated cell uses the same binaries and schema and can have customer-specific network routing, keys and capacity limits.

| Runtime | Dependencies and outputs | Scaling and failure isolation |
| --- | --- | --- |
| Edge and tenant router | Maps an authenticated organization or a signature-verified installation to its home cell. The directory contains tenant ID, integration ID, region, state and routing epoch. | Replicated routing metadata. Source, model examples, patches and reports stay in the cell. Stale routing yields retry or maintenance status. |
| Console/API and webhook ingress | OIDC organization membership, GitHub App events, registered CD reporters. Commits commands and inbox receipts to PostgreSQL. | Stateless replicas in separate failure zones. Separate ingress budgets for people, webhooks, and reporters. |
| Scheduler and campaign workers | Lease tenant-scoped jobs, read immutable manifests, persist decisions, dispatch review or publication. | Weighted fair dispatch, per-tenant ceilings and job classes. PostgreSQL is the authoritative work ledger. |
| Source and publication broker | Fetches pinned Git trees and creates app-owned draft PR branches. Holds GitHub signing capability and requests scoped installation tokens. | Separate credentials for fetch and publication. An emergency publication switch leaves read and evidence services usable. |
| Parser and build pool | Parses and transforms Java, resolves dependencies through a scoped mirror, compiles and runs repository-owned tests. Emits digests and sanitized reports. | One disposable VM-isolated job per checkout. Separate node pool, network policy, resource budget and identity. |
| Inference pool | Reads a tenant's candidate vectors and a signed bundle, ranks applicable operations, returns evidence and confidence. | CPU inference initially. Batch compatible requests within a tenant. Introduce accelerator replicas when latency and spend justify them. |
| Evidence and projection worker | Validates builder attestations, verifies the built source, consumes rollout receipts, recomputes coverage, and produces exports. | Dedicated queue capacity prevents large build campaigns from delaying a rollback notification. |
| Offline training and registry | Builds licensed datasets, trains and calibrates weights, evaluates against frozen baselines and signs approved bundles. | Separate environment. A registry mirror serves approved immutable bundles to each authorized cell. |

The React console and Python API share the public contract. Orchestration and projection initially share the API's Python domain library and run as independent worker processes. A Java executable owns Maven resolution and the edit catalog. PostgreSQL holds authoritative state. Immutable objects hold large inputs, outputs and exports. The inference worker loads its own PyTorch model. This layout allows independent scaling without requiring a service for every state transition.

## CloudWard integration

The CloudWard API reads the current patch coverage for one registered Graft workload over a private service endpoint. Graft resolves an explicit CloudWard user and workspace binding to an existing Graft membership, checks the repository grant, and reads its coverage projection in a tenant-scoped transaction. CloudWard joins that result to its own readiness and incident history through the configured workload link. The services own their data and deploy independently. The [CloudWard connector guide](cloudward-integration.md) describes the implemented read path and the evidence producers required for live coverage.

## User experience and authorization

| Surface | Information and actions | Enforcement |
| --- | --- | --- |
| Organization setup | Sign in, install the GitHub App, select permitted repos, register service/environment mappings and reporter identities | Tenant admin. Verify connector ownership at the provider. Bind OIDC identities by issuer and subject. |
| Campaign preview | Show the approved hunks, resolved versions, included repositories and workloads, uninstrumented services, test requirements, and estimated build minutes | Campaign owner with access to the seed and targeted repos. Activation checks the current preview and quota. |
| Maintainer inbox | View the seed and target diff, model rationale, test runs, unsupported cases, and who owns the review | Repository grants apply to each row, file, log and signed download. The maintainer can defer or reject a suggestion. |
| Rollout dashboard | Show source status beside workload status, evidence age, exceptions, last known good state and next owner | View filtered totals using authorized targets only. An org-wide export requires organization-wide evidence access. |
| Operations console | Pause publication, drain a cell, freeze a model, rotate a reporter, restore state or replay evidence | Operator identity, scoped time-limited access and immutable audit record. Emergency recovery requires a second operator for promotion of a writer cell. |

Accessibility requirements include keyboard navigation, text labels on every status, downloadable evidence, and timestamps with explicit time zones. A dashboard read succeeds even while builds are paused. Display freshness and pending recomputation prominently.

## Dependency direction and implementation layout

| Proposed package | Owns | Prohibited dependency |
| --- | --- | --- |
| `apps/console` | Typed API client, campaign and review surfaces | Database, provider tokens |
| `services/api` and `domain/` | Authenticated commands, authorization and state transitions | Running user code or shelling out to build tools |
| `services/worker` and `adapters/` | Queue consumers, source, CD, registry and object-store ports | Direct database changes outside the domain transaction layer |
| `services/java-worker` | Resolver, typed index, patch planning primitives and verification | Publication credentials and control-plane connectivity |
| `ml/` | Dataset tooling, experiment definitions, evaluation and model service | Implicit access to production training data |
| `infra/` and `contracts/` | Infrastructure definitions, migrations, compatibility checks and signed build inputs | Customer source in images, fixtures, or deployment manifests |

These are implementation boundaries for the engineering team. The present repository delivers architecture artifacts. Each adapter must accept immutable inputs and return normalized, versioned outputs. Add a source provider by implementing repository enumeration, scoped fetch, draft publication, checks, reconciliation and revocation. Add a language by supplying a resolver, type index, edit catalog, deterministic verifier, sandbox profile and evaluation corpus. Add a CD system by proving artifact identity, reporter continuity and complete active-set reporting. Run the same failure and compatibility suite for every adapter.

## Decisions and revisit criteria

| Decision | Rationale | Revisit when |
| --- | --- | --- |
| One active region per tenant | Gives deployment revisions, audit and PR publication a clear writer during retries and failover | A contractual latency or recovery objective requires multi-region writes and conflict resolution has been tested |
| PostgreSQL transactional jobs and inbox | Campaign changes, deduplication and intended external writes commit atomically | Queue lag or lock contention exceeds the cell budget after indexing and capacity isolation. An external transport may fan out messages while the ledger stays authoritative. |
| Typed edits with a trained ranker | Edits are reviewable, replayable and tied to the customer's approved example | A new edit family demonstrates safe improvement on independent repositories and passes the model promotion gate |
| Human review and independent deployment evidence | Prevents a source suggestion or passing CI check from being reported as a production fix | A customer supplies new verifiable attestation or rollout evidence through a qualified adapter |
| Billing by managed scope with usage accounting | Customers can budget for covered repositories while Graft can attribute sandbox and inference costs | Paid pilots show a different unit tracks value and cost more reliably |
