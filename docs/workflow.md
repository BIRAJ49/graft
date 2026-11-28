# Campaign and integration workflow

## 1. Product boundary

Graft coordinates a security update across independently owned services. The buyer is the platform engineering or product security lead who owns the rollout. Repository maintainers retain control of their code. A campaign begins with a reviewed example and ends with an accounting of deployed, outstanding, exempted, and unobservable workloads.

The first certified adapter combination uses GitHub Cloud, Java, Maven, a shared internal library, and one tracked release branch per repository per campaign. A repository may contain several Maven modules and deploy several workloads. The [production architecture](architecture.md) defines regional cells, tenancy, and execution boundaries for both shared and dedicated installations.

| User | Primary decision | Interface |
| --- | --- | --- |
| Platform engineer | Which approved fix, repositories, library versions, and environments belong in this rollout? | Campaign creation and preview |
| Repository maintainer | Does this change preserve my service's behavior and security guarantees? | Draft pull request with the example, diff, test evidence, and limitations |
| Product security lead | Which running workloads still need attention, and who owns the next step? | Coverage view and evidence export |
| Tenant administrator | Which repositories, build profiles, identities, retention rules, and deployment reporters may Graft use? | Installation and policy settings |

## 2. Components and ownership

![Graft control plane, execution plane, and customer integrations](system.svg)

[Editable Graphviz diagram](system.dot)

| Component | Responsibility and boundary | Proposed implementation |
| --- | --- | --- |
| Console and API | Sign users in, authorize commands, capture scope, display the reasons and evidence behind each state | React/TypeScript console, Python/FastAPI API, organization OIDC |
| Integration gateway | Validate GitHub webhook signatures over the raw bytes, resolve the installation, persist deliveries, and verify deployment reporter identities | A module in the API with a separate ingress route and secret scope |
| Campaign worker | Persist stage transitions, lease jobs, reconcile remote operations, pace campaigns, and notify owners through the pull request | A separate Python process sharing the API's domain code |
| Source and publication adapter | Fetch permitted snapshots at immutable Git SHAs, normalize repository metadata, and publish a validated diff to an app-owned branch | GitHub App with repository-scoped, short-lived installation tokens |
| Java analysis and rewrite worker | Resolve Maven modules and effective dependencies, extract typed Java references, apply a limited catalog of edit operations, and return a diff and build report | Java with Maven and OpenRewrite, launched inside an ephemeral sandbox |
| Inference worker | Retrieve likely matching call sites, rank supported transformations, and abstain when evidence is insufficient | Tenant-scoped retrieval and a versioned, self-hosted model. See [model design](model.md). |
| Offline trainer | Build licensed datasets, run baselines and regression evaluations, and publish an approved model bundle | Python/PyTorch batch jobs in a separate training environment |
| State and artifacts | Store authoritative decisions and evidence references in PostgreSQL. Store immutable source snapshots, diffs, sanitized reports, and approved weights as encrypted objects | PostgreSQL job table for the pilot, object storage with tenant-scoped keys and expiry rules |

The API and campaign worker can ship from one codebase. The Java runtime, model serving, and training have separate execution and credential boundaries. A broker, vector database, or independently deployed service per workflow stage offers little benefit at pilot scale.

## 3. One campaign from seed to deployment

1. **Install and scope.** An administrator connects selected repositories, maps maintainer teams, registers target workloads and environments, and binds trusted CI checks and deployment reporter identities. The preview shows which repositories have enough information to analyze and which workloads have release evidence.
2. **Approve the example.** A platform engineer selects a merged pull request, the Maven coordinates and target version, and the commits or hunks that implement the upgrade. Graft records the reviewed before/after SHAs, including the actual merged tree. It extracts changed dependency declarations and typed call sites. A mixed-purpose or ambiguous diff goes back to the engineer for a narrower selection.
3. **Freeze scope.** The preview pins the exact evaluator, coordinate, version, scope digest and stored manifest reference. Activation seals that same resolved preview while the evaluator remains approved. The owner can revise draft inputs or cancel an unresolved draft before activation. A newly discovered repository or workload can enter a successor campaign. Seal the expected service and environment inventory, including individual missing bindings. The original denominator stays available for audit.
4. **Find candidates.** The indexer reads pinned checkouts. It resolves parent POMs, BOMs, dependency management, profiles, and module dependencies in the approved build environment. Deterministic coordinate and typed reference analysis enumerates candidates. Lexically relevant unresolved types, unknown profiles, missing dependencies and unsupported patterns remain visible as needs review.
5. **Propose a change.** The typed-rule baseline plans supported edits. A promoted ranker can prioritize applicable sites and bindings using the seed as an example. The rewrite worker applies the chosen operations to a temporary checkout. It must keep the edit inside the approved module, resolve expected types, and produce a diff within policy. Low-confidence cases carry a reason and go to a maintainer.
6. **Verify and publish.** Run the configured dependency resolution, compile, unit tests, and any required security-behavior tests. Compare with the base build when a failure may predate the change. On successful verification, recheck the target branch head and campaign state, then create a draft PR. The PR includes the seed, affected modules, model version, tested SHA, changed behaviors, and reports. The repository's required CI runs on the published head.
7. **Review and merge.** The maintainer can accept, edit, reject, or defer the change. A new commit invalidates evidence tied to the old tree. Re-evaluate the final content, including squash or merge-queue results, before crediting the source fix. The campaign has no merge credential separate from the repository's normal review process and never requests a merge.
8. **Verify the rollout.** Link the current production workload receipt to its immutable artifact digest and build provenance, then check the built source for the approved change. The dashboard shows the workload, environment, source revision, digest, deployment time, and reason for its current status. A rollback may reopen a previously complete campaign.

### Example

A security fix in an internal authentication library changes how callers construct a tenant-scoped client. Billing provides the reviewed upgrade. Orders uses the same typed caller pattern, so Graft can propose the dependency change and caller adaptation together. Search wraps the old API and has no equivalent tenant identifier at the call site, so Graft assigns manual review. Reporting has merged the update but production still reports its previous image. These three services appear as **ready for review**, **needs maintainer input**, and **merged, awaiting deployment** respectively.

## 4. Campaign states and evidence

Maintain separate records for the repository decision, each patch attempt, and the current workload. A single progress flag cannot represent a merged patch, a failed build in another service, and a partially deployed release.

| Record | Lifecycle or derived result | Evidence needed to advance |
| --- | --- | --- |
| Campaign | draft → active ↔ paused → closed, or canceled | Explicit authorized command. Closing requires a coverage snapshot. Reconciliation reopens a closed campaign if production regresses. Canceling stops new work and preserves history. |
| Target repository | pending → applicable, already fixed, unaffected, or needs review | A resolved dependency and typed usage, affirmative fixed evidence, or affirmative exclusion for the pinned profile. Missing evidence stays unresolved. |
| Attempt | planned → verifying → ready | Frozen base SHA, engine and tool inputs, and immutable plan and verification manifests. Failure, supersession, or decline carries a reason. |
| Pull request | publishing → open → merged or closed | Stable provider PR identity, per-head check history, and the final merge SHA. |
| Workload and environment | unknown, pending deployment, partial rollout, fixed, unaffected, or regressed | The exact module and profile matter. Affirmative unaffected evidence can close one sibling workload while another still needs a fix. |

**Coverage calculation.** Freeze the list of in-scope service/environment pairs. Count a workload as fixed when every artifact currently serving traffic has a verified fix. An approved, evidenced exclusion is reported separately. Expired evidence, an uninstrumented workload, mixed versions, or an unresolved repository stays in the denominator. A repository with no workload inventory appears as a repository-level gap. A repository with one mapped workload and one missing expected workload has an individual gap. Both block closure. The claim is completeness for the approved scope. Broader organization-wide coverage requires an independently reconciled organization inventory. Report counts and the observation time together.

**Deployment evidence contract.** The reporter sends a complete active artifact set for one workload/environment, a rollout generation and monotonically increasing revision, an observation time, and provider evidence references. A revision represents an observation of serving state, including canaries and rollbacks. Reject conflicting payloads for the same generation/revision. Advance the current view only for a newer trusted observation. A reset of the generation requires an administrator-authorized reporter handover. Store receipts append-only. A failed deploy event by itself cannot establish what is running. An incomplete serving set reports `observability: unknown` with no digests and supersedes the prior set. See the [reporter qualification rules](build-and-rollout.md#report-the-serving-set).

**Build evidence contract.** A trusted build attestation binds repository and source revision to the artifact digest. A semantic assessment binds the campaign fix to that built revision. Cache results by the evidence and evaluator versions. An ancestor containing the fix is insufficient if the change was later reverted. Unknown provenance leaves the artifact pending investigation. GitHub deployments can supply events, and a customer CD adapter supplies the complete active set when the provider lacks it. [GitHub deployment statuses](https://docs.github.com/en/rest/deployments/statuses) · [SLSA provenance](https://slsa.dev/spec/v1.2/provenance)

A typical canary receipt for the Orders production workload looks like this. The authenticated route identifies the workload. The reporter is authorized specifically for that workload and its current generation.

```json
{
  "generation": 1,
  "revision": 42,
  "observed_at": "2026-11-26T09:30:00Z",
  "observability": "complete",
  "active_artifact_digests": [
    "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  ],
  "evidence_ref": "rollout/orders-prod/42"
}
```

If only the second digest contains the fix and the first is confirmed unpatched, the workload is partially rolled out. A newer receipt listing only the second digest confirms coverage. An older revision received later cannot undo that observation. A subsequent rollout of the original digest is a real regression. When an active digest lacks a valid assessment, coverage is unknown.

## 5. Interfaces

| Operation | Inputs | Result |
| --- | --- | --- |
| `POST /v1/campaigns` | Seed repository/PR, patch selection, library coordinate and target version, repository scope, build policy, environments | Draft identity and scope preview job |
| `POST /v1/campaigns/{id}/actions` | Action such as activate, pause, resume, close or cancel, expected revision, reason | Updated revision or a conflict that prompts refresh |
| `GET /v1/campaigns/{id}/targets` | Cursor and optional repository, environment, or state filters | Repository decisions, attempts, workload coverage, evidence age and responsible teams |
| `POST /v1/campaigns/{id}/targets/{repo}/decisions` | Attempt, review outcome, PR ID and expected head for an open draft, passing verification for acceptance | Audited decision for the exact reviewed revision |
| Workload exclusion routes | Exact campaign, target and workload, supporting evidence and expiry | Workload-specific exclusion or revocation and coverage recomputation |
| `POST /v1/integrations/github/events` | Signed body and GitHub delivery identifier | Durable receipt before acknowledgment, async processing |
| `POST /v1/workloads/{id}/observations` | Authenticated full active set, generation, revision, observation time, source references | Stored observation or a replay/conflict result |
| `GET /v1/campaigns/{id}/evidence` | Tenant-scoped campaign and snapshot time | Export of decisions, missing evidence, signed report references, and rollout observations |

User commands carry an idempotency key and a request-body hash. Reuse with a different body returns a conflict. Resolve the tenant from the authenticated membership or installation. Every object lookup checks tenant scope and repository permissions. Console sessions use short-lived cookies and CSRF protection. Deployment reporters have workload-scoped identities with audience and expiry checks. Webhook deliveries use GitHub's signing protocol and a delivery ledger. [GitHub webhook validation](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)

## 6. Persistence and consistency

The [PostgreSQL schema](schema.sql) contains the core records and uniqueness constraints. The console can project a campaign directly from these records in the pilot. A cached view must expose its update time. Source snapshots and reports are immutable objects referenced by tenant-scoped object key and digest. Re-check digest and tenant ownership on retrieval.

| Group | Durable records | Important invariant |
| --- | --- | --- |
| Identity and scope | Tenant, membership, installation, repository, workload, campaign, target, target workload | Cross-tenant relations are impossible through composite foreign keys. Snapshot the selected scope before activation. |
| Patches and review | Attempt, PR, PR head verification, review decision | The attempt pins the base, engine, tool and policy. The PR retains its identity while its head changes. Each verification retains its checked SHA. |
| Rollout | Deployment observation, artifact assessment | Deduplicate observations by workload, generation and revision. Verify provenance and target source per digest. |
| Coordination | Inbound event, command receipt, work item, audit event | Persist receipt, state transition and next work in the same transaction. Remote calls happen outside the transaction. |

**Job execution.** Lease eligible jobs with `FOR UPDATE SKIP LOCKED`, record a lease token and expiry, heartbeat long jobs, and condition completion on that token. Use bounded retries with jitter, honor provider rate limits, and route exhausted jobs to manual retry. Jobs carry a tenant, campaign revision, target base, and deterministic operation key where applicable. A worker recovering an expired lease reconciles any previous remote side effect first.

**Publication recovery.** Persist an intent and deterministic branch name before remote writes. Compare the latest base with the pinned inputs, including changed files, resolved dependency/profile configuration and policy. A relevant or unverified base change supersedes the attempt. Permit reuse only when the policy verifies input equivalence and the candidate still passes on the current base. On timeout after a push or PR creation, reconcile provider state before retry. A maintainer edit keeps the same PR identity and triggers new verification. Use GitHub’s conditional head check, such as `expectedHeadOid` on `createCommitOnBranch`, when advancing an app-owned head. On timeout, inspect the stable branch and PR identities and verify the actual tree before any retry. On a moved base, rerun verification or supersede the attempt. Do not mutate a maintainer-edited head. If policy authorizes automatic closure, close an obsolete app-owned draft only after confirming its current head still matches the app’s published SHA. Keep maintainer-edited drafts for maintainer disposition. A reject decision stops Graft automation and follows the same closure policy. Serialize publication in the repository/base-branch lane and enforce team and repository draft limits. GitHub owns PR state. PR-head checks and merge-group checks each bind their own checked SHA. The final merge tree receives a separate source assessment. [GitHub pull request API](https://docs.github.com/en/rest/pulls/pulls) · [GitHub merge-group event](https://docs.github.com/en/webhooks/webhook-events-and-payloads#merge_group)

**External events.** Webhooks are hints to reconcile current provider state. Process deliveries at least once, retain delivery identities, and poll active campaigns after gaps. Out-of-order check results cannot certify a newer SHA. Cancellation stops dispatch and pending writes. If cancellation races with a remote write, reconcile and expose the resulting draft PR to its owner.

**Database access.** The schema enforces tenant filtering. Deployment roles add least-privilege grants, including insert-only access for the evidence and audit writers. The authentication gateway needs a narrowly privileged lookup that maps a verified GitHub installation or an authenticated membership to a tenant before starting a tenant-scoped transaction. Expose only that mapping through an audited database function with a fixed search path. The scheduler uses a similar narrow list of active tenant IDs, then leases work inside each tenant's scope. Use transaction-local context for pooled connections. The application checks team-to-repository permissions in addition to database tenant isolation.

## 7. Security and tenant isolation

| Boundary | Design |
| --- | --- |
| GitHub installation | Request metadata and checks read, content read/write and pull request write where needed. Add Actions or deployment read access only for enabled integrations. Validate installation, repository selection, and current account access before issuing tokens. Disable access on uninstall. |
| Source access and secrets | A credential broker fetches source and publishes validated changes. Sandboxes and model inputs never receive an installation token. A scoped proxy supplies approved private packages through a cache. Secrets are held in a managed secret store and rotated. |
| Untrusted repositories | Maven plugins, tests and build scripts can execute repository code. Use single-job VM-grade isolation with ephemeral disk, a nonprivileged user, CPU/memory/time limits, no host mounts, blocked metadata access, and default-deny egress. The package proxy permits only approved artifacts. Keep build and publication identities separate. |
| Pull request workflows | Onboard repositories only after reviewing privileged workflows and their handling of app-created branches. Require ordinary PR protection and trusted check identities. Detect workflow-policy drift before publishing. Changes to workflows, test expectations, approval rules, or protected release credentials require an independently authorized change outside the pilot edit catalog. [GitHub Actions secure use](https://docs.github.com/en/actions/reference/security/secure-use) |
| Tenant data | Enforce tenant-scoped SQL relationships and row-level policies. Bind each database transaction and inference request to one authenticated tenant. Partition search indexes, cache keys, object prefixes, encryption permissions, and logs by tenant. Include tenant scope in every job lease. |
| Model and training | Serve signed, versioned bundles. Load approved weights and tokenizer/config hashes. Private code stays within the tenant's processing boundary. Training use requires a recorded opt-in and remains separate from normal inference. |
| Human authorization | An admin defines installation and retention policies, a campaign owner approves scope, and a repository maintainer controls foreground code review. Exemptions require an owner, reason, evidence, and expiry. Audit source access, PR writes, permission changes, exports, and model promotion. |

Use the retention policy in [security and operations](operations.md#data-lifecycle-and-rollout). Redact credentials and source lines from operational telemetry. On offboarding, revoke credentials, stop jobs, expire signed object links, remove tenant objects and indexes, and track backup expiry against the agreed retention period.

## 8. Operating the service

**Topology.** Run stateless API replicas behind TLS and an authenticated console. Give orchestration, publication, inference, and sandbox provisioning distinct service identities. Store campaign state in PostgreSQL with point-in-time recovery. Workers consume immutable model and parser images by digest. Keep the offline trainer outside the production execution network. Deploy schema changes with backward-compatible expand/migrate/contract releases.

**Development topology.** A local profile can run the API, worker, PostgreSQL, file-backed object storage and a recorded GitHub adapter. Use a tiny synthetic multi-repository Maven fixture with a seed, a straightforward match, an ambiguous wrapper, and a stale production digest. Replay the same scenario in integration CI against a real database. Execute untrusted customer builds only in the isolated runner tier. A staging installation uses dedicated repositories, test identities, and signed synthetic CD receipts before a production installation is authorized.

**Capacity and cost.** Compilation and test minutes are the first cost to measure. Cache immutable dependency artifacts and typed indexes by tenant, base SHA, parser version and build-profile hash. Never reuse writable build directories. Deduplicate indexing across campaigns, cap concurrent work per tenant, and prioritize interactive previews over bulk verification. Scale sandboxes by queue age and estimated build minutes. Measure cost per accepted pull request.

**Signals.** Record request and trace IDs, tenant, campaign, stage, attempt, model version and base SHA. Track webhook durability latency, queue age, provider throttling, sandbox failure reasons, stale deployments, missing provenance, model abstentions, human rework, and time from seed approval to production coverage. Page for failed receipt persistence, stuck leases, sustained publication failures, or a growing evidence backlog. The campaign owner sees actionable blockers such as “private dependency unavailable.”

**Pilot service objectives.** Proposed targets are p95 under 2 seconds to durably acknowledge valid webhooks and under 5 minutes from a trusted CD receipt to a refreshed workload view under normal operation. Measure build turnaround separately by customer test duration. A pilot load exercise should cover 50 repositories, 5 concurrent sandboxes, duplicate deliveries, and an interrupted publication before increasing those limits.

| Failure | Recovery and user-visible effect |
| --- | --- |
| Provider outage or expired token | Reissue a scoped token, retry within limits, reconcile on recovery, and show the last successful sync time |
| Missing build profile or dependency | Mark the target unresolved. Restore the same pinned dependency inputs for a retry. A different sealed profile requires a successor campaign. |
| Flaky or failing base build | Record both reports. A maintainer can investigate or authorize a fresh run. No automatic passing result is issued |
| Unavailable inference or withdrawn model | Retry a transient outage with the pinned bundle. Withdrawal stops new publication using that bundle. Select an approved replacement in a successor campaign. |
| Lost worker after PR creation | Reconcile the deterministic head branch and PR, record the remote identity and resume without opening a duplicate |
| Stale CD feed or rollback | Show evidence age. Move the workload to unknown on expiry or regressed when a verified fix leaves production |
| Database restore | Stop external writes, restore to a known timestamp, reconcile remote PRs and reporter observations, then resume work |

## 9. Retry and supersession

| Change | Record to create | Required check |
| --- | --- | --- |
| Transient runner, package or network failure | Retry the same job or attempt | Exact original input digest and still-valid lease and approvals |
| New base in the same frozen scope | Successor attempt on the same target | Recheck grants, sealed engine, policy, module, profile and rules against the new tree |
| Different profile, policy, workload denominator, engine or evaluator | Successor campaign | Owner approves a new preview and seal. Preserve the predecessor and its evidence. |
| Withdrawn shadow bundle | Stop new shadow jobs | Keep deterministic publication eligible only while its sealed engine and evaluator remain approved |
| Withdrawn publication engine or operation family | Freeze eligible unpublished work and reconcile open drafts | A new signed immutable bundle carries only independently qualified families. Existing drafts require review before a successor replaces them. |

## 10. Implementation roadmap

Use the [ten-week roadmap](implementation-plan/roadmap.md) for sequencing and the independent pilot and model gates.
