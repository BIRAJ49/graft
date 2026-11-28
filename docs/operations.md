# Production security and operations

## Infrastructure and traffic

Each active cell runs in one residency region across at least two failure zones. Place the edge behind TLS termination and rate limiting. API, integration and worker processes use private subnets. Only inbound API/webhook routes and a tightly scoped egress proxy are public-facing. Use managed PostgreSQL with synchronous in-region standby, point-in-time recovery and encrypted backups. Replicate immutable evidence and model bundles to a recovery location consistent with the customer's residency agreement.

```mermaid
flowchart TB
  Users[Users and GitHub] --> Edge[TLS edge and routing directory]
  CD[Customer deployment reporter] --> Edge
  Edge --> API[Active regional API replicas]
  API --> DB[(Multi-zone PostgreSQL)]
  DB --> W[Campaign and evidence workers]
  W --> IB[Identity and publication broker]
  IB --> Git[GitHub API]
  W --> M[Private inference pool]
  W --> R[Offline disposable build VMs]
  W --> F[Restricted dependency resolution]
  F --> P[Approved package proxy]
  F --> R[Sealed dependency cache]
  W --> O[(Regional objects and evidence)]
  DB -. encrypted backups .-> DR[Recovery cell]
  O -. allowed replication .-> DR
```

Use separate namespaces and identities for ingress, orchestration, inference, provisioner, evidence, publishing, and training. Runtime isolation for customer code requires a VM-backed runtime or dedicated disposable VM. A Kubernetes RuntimeClass selects a configured runtime handler. Deploy and attest that handler on the allowed nodes. Reserve CPU, memory and storage at admission. Deny host devices, cloud metadata, privilege escalation and inbound network listeners. Destroy ephemeral volumes after every job. [Kubernetes runtime classes](https://v1-34.docs.kubernetes.io/docs/concepts/containers/runtime-class/)

**Object capabilities.** The orchestrator issues a lease-bound manifest listing the allowed tenant, input digests, output prefix, deadline and byte limits. A trusted sidecar retrieves approved inputs before running customer code and uploads only allowed outputs after completion. The guest never sees object-store credentials. Only the controlled package proxy can reach approved upstreams. Cache by tenant, coordinates, content digest and policy revision; record resolved digests, including plugins. Build logs and diffs are untrusted content in the console. Escape output and scrub secrets before persistence.

Resolve dependencies in a restricted preparatory environment for each exact tree, including the post-edit candidate tree. Apply the [two-phase resolution protocol](build-and-rollout.md#resolve-the-exact-build-inputs). Parse permitted metadata and fetch approved POMs, plugins and artifacts through the package proxy. Treat repository Maven extensions and custom build logic as untrusted. A build requiring them during resolution goes to review until a supported resolution profile is available. Record the exact inputs and cache archive digest in the [dependency manifest](contracts/manifests/resolved-dependencies.schema.json).

Run indexing, compile, tests and built-source assessment with the profile's pinned Maven distribution in offline mode and with network disabled. Start from a digest-verified staged cache and disposable writable overlay. Use the packaged Maven binary in workers and reject dependency misses as unresolved evidence. Qualify any external side service through a separate runner profile. [Maven repositories](https://maven.apache.org/guides/introduction/introduction-to-repositories.html)

Configure [package policy](contracts/manifests/package-policy.schema.json) per tenant using an immutable manifest. Route by the longest segment-boundary prefix. Validate mirror references and access classes. Fail closed when a private route is missing or unavailable. Resolve opaque credential references only in the approved package broker, bind them to the intended mirror, and keep them outside build guests. Validate endpoints and pinned artifact digests before reuse. [Maven mirror settings](https://maven.apache.org/guides/mini/guide-mirror-settings.html)

## Threat model and controls

| Asset or boundary | Failure being designed for | Control and acceptance evidence |
| --- | --- | --- |
| Repository source and private libraries | A job reads another customer's code, package, or cache entry | Tenant-bound manifest, per-tenant indexes and encryption context, scoped package proxy, cross-tenant denial tests |
| Publication authority | A workflow, model output or sandbox publishes beyond its authorized edit | Credential broker, signed intent, allowlisted file/operation catalog, read-only runner, protected-branch review and provider reconciliation |
| Account and webhook identity | Spoofed events, repeated callbacks, stale membership or installation transfer | Signature validation, single-use state, issuer/subject binding, role recheck, payload digest, transfer quarantine and reauthorization |
| CI evidence | A check with the same name or a result for an older tree is credited | Bind to provider app/workflow identity, repository, exact head or merge tree, operation policy and result; re-evaluate on new commits |
| Deployment evidence | A partial rollout, mutable image tag or rollback yields false coverage | Workload-scoped identity, complete digest set, attestation binding, generation/revision checks, expiry and fixed milestones |
| ML supply chain | Data use exceeds consent, a registry artifact changes, or a proposed binding changes security behavior | Lineage manifests, signed bundles pinned by digest, separated trainer and approver identities, deterministic validation, abstention, revocation |
| Operations and exports | Sensitive source leaks into logs or reports outlive access rights | Metadata-only operational traces, encrypted tenant objects, short-lived signed URLs, permission recheck at export, append-only audit |
| Tenant or regional outage | Old and new workers both write after a restore | Single-writer epoch, broker fencing, short-lived leases, old-cell drain, replay and reconciliation before resuming publication |

### Database and identity policy

Use a migration owner, a read-only API role, a command role, inbox writer, orchestration role, projection role, snapshot signer and retention role. Grant table/column operations per responsibility. The inbox writer can insert and read its deduplication key. The projector appends assessments and refreshes milestones. The signer calls a one-way completion function for a specific snapshot and payload digest. Apply [runtime grants](runtime-grants.sql) after the cell schema. Runtime identities have no table ownership, schema creation rights or RLS bypass. Protect sealed scope, seed fields, audit records and receipt bodies with column grants or domain commands. Offboarding uses a separate audited retention workflow. Database administrators are a privileged trust boundary.

Bind the authenticated tenant with transaction-local database context, including when using a connection pool. Run queries with parameters. Restrict tenant-resolution functions to the small directory role with a fixed search path. The application enforces repository grants inside the tenant, including in cache keys, export downloads and signed URLs. Use invoker-rights projection views. Queue roles restrict leasing by job class in addition to tenant isolation. The runner leases preview and verification, the broker leases publication, and the projector leases evidence and export. [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)

Control signing keys reside in a managed key service. Publish public verification keys with a key ID, activation time and revocation state. During routine rotation accept an overlap for verifying historical evidence and issue new signatures with the new key only. On compromise, revoke the key, identify affected artifacts and signed snapshots by key ID, mark impacted coverage unknown, rebuild trustworthy evidence, and issue superseding reports. Application logs contain references to keys only.

For the CloudWard connector, use a private HTTPS origin and a dedicated runtime signing key shared with the CloudWard API. The connector uses one active key and explicit user bindings. Coordinate rotation across both API processes. See [configuration and troubleshooting](cloudward-integration.md#configure-the-connector).

## Capacity and economics

The following planning example makes the cost assumptions inspectable. Replace them with measured pilot distributions before committing capacity.

| Input or result for one cell | Planning value and calculation |
| --- | --- |
| Managed inventory | 100 tenants × 100 repositories = 10,000 repositories |
| Verification demand | 1,200 verification jobs/day × 8 mean minutes = 9,600 sandbox-minutes/day |
| Average occupied sandboxes | 9,600 ÷ 1,440 = 6.7 |
| Peak provisioned capacity | 4× peak factor × 6.7 ÷ 0.70 target utilization, rounded up to 39 slots |
| Execution envelope | At 2 vCPU and 4 GiB per slot, maximum 78 vCPU and 156 GiB for the guest pool, plus nodes, VM overhead and system reserves |
| Temporary artifacts | At 15 MiB per completed build × 1,200/day × 7 days, approximately 123 GiB before replication and compression |
| Receipt freshness | 2,000 production workloads reporting every 5 minutes average 6.7 submissions/second. Unchanged active sets update the latest heartbeat. Size immutable observation storage from measured rollout transitions. |

The observation ledger uses hash partitions on tenant and workload so generation and revision deduplication stays enforced. Renew unchanged state through heartbeats. Keep compact projection records and the referenced assessment and builder trust data for the supported campaign evidence lifetime. Archive each receipt for every sealed campaign that references it before purging the raw row. Remove obsolete heartbeat rows in indexed batches and retain the latest receipt in the current generation of each active workload even if heartbeats are its only freshness source. During retention acquire the workload row lock before deleting receipts. Profile replay and trust-aware live reads under expected history and campaign fan-out. [PostgreSQL partitioning](https://www.postgresql.org/docs/18/ddl-partitioning.html)

Keep dedicated queue capacity for receipts and evidence projections. Apply tenant quotas to concurrent builds, queued work, build minutes, source bytes and export requests. Use weighted round-robin across tenants, deadline ordering within job class, and a configurable burst allowance. At quota, continue accepting deployment receipts and show build backlog or deferred previews. Reduce indexing batch size before increasing sandbox concurrency. Load-test the proxy, database, provider rate limits and runner startup together.

Calculate cost per accepted update as (sandbox compute + inference + cache/storage + provider traffic + allocated control-plane costs) ÷ accepted fixes. Track useful review minutes saved separately. Write finalized usage once per job/unit. Retries that actually consume resources receive separate execution accounting in the job manifest; a settlement job aggregates and inserts one usage entry per logical job/unit. Do not double charge replayed events. Invoice from an auditable period snapshot and correct discrepancies with separately authorized adjustments. Managed repositories and compute ceilings are the proposed commercial units.

## Reliability and instrumentation

| Objective over 30 days | Target | Measurement and exclusions |
| --- | --- | --- |
| Authenticated campaign read availability | 99.9% | Successful or correct authorization responses / eligible requests. Count internal timeouts as failures. |
| Accepted webhook durability | p95 under 2 seconds | Edge arrival to committed inbox and job. Invalid signatures tracked separately. |
| Current rollout update | 99% within 5 minutes | Verified receipt arrival to refreshed authorized coverage. Measure unreachable customer reporters separately as evidence age. |
| Regional recovery | RPO ≤15 minutes, RTO ≤4 hours | Restore the most recent valid regional checkpoint, fence the failed writer and enable verified reads/writes. Exercise quarterly. |

99.9% availability corresponds to about 43 minutes of unavailability in 30 days. Alert on fast and slow error-budget burn. Track job age by class, expired leases, duplicate publications, signature failures, unavailable attestations, unknown coverage, abstention rates by operation family, and sandbox minutes per accepted change. Use request, campaign, attempt and job IDs for restricted drill-down. Keep high-cardinality identifiers out of metric labels. Redact source content and tokens from traces and logs. [OpenTelemetry signals](https://opentelemetry.io/docs/concepts/signals/)

| Incident | Immediate containment | Recovery and release condition |
| --- | --- | --- |
| Publication duplication or incorrect diff | Disable publication for affected attempts, retain remote branch identity and pinned evidence | Inspect actual provider state, reconcile intended vs. published tree, notify affected maintainers, re-enable after a witnessed replay |
| Model-quality regression | Freeze affected operation/bundle; halt unpublished proposals | Compare baseline on the same corpus, identify affected draft PRs and review them, restore the last approved bundle |
| Evidence signer or builder trust compromised | Withdraw trust, suspend affected fixed claims and exports | Revalidate historical milestones as well as current digests. Refresh affected projections, issue superseding reports, notify consumers and retain the prior audit records. |
| Provider outage | Preserve ingress backlog, suspend writes and honor rate limits | Reconcile installation scope, branch heads, PRs and checks before publishing new drafts |
| Database/cell failure | Fence old writer at router and credential broker, stop jobs and external writes | Restore DB and objects, verify keys, reconcile providers, solicit a fresh full-set receipt per reporter, compare sample coverage, then promote |
| Suspected tenant isolation failure | Disable affected credential path, isolate cell and preserve scoped audit evidence | Establish affected tenant/object set, rotate capabilities, validate boundary tests and require security owner sign-off |

Take encrypted base backups, maintain continuous transaction-log archiving, and verify object versions before declaring a restore point usable. Restore monthly into an isolated cell with outbound publication disabled. Compare row counts, tenant boundaries, sampled evidence digests, foreign-key integrity and the workload projection. Keep recovery infrastructure and signing material in separate failure domains. If residency forbids another region, offer in-region restore with separately negotiated regional-loss objectives.

## Data lifecycle and rollout

| Data | Default design retention | Lifecycle |
| --- | --- | --- |
| Input archives, candidate vectors, unsanitized transient output | Job lifetime for raw transient data; maximum 7 days for approved cached inputs | Per-tenant keys, expiry, object deletion, index compaction and measured deletion lag |
| Sanitized reports, audit evidence, review feedback | 90 days unless a tenant policy and agreement specify another period | Snapshot and sign audit/export content; reconcile object expiry with database references and expose expired references |
| Commands, webhook identities and job receipts | At least the published retry/reconciliation window; initial target 30 days | Retain deduplication keys even if raw bodies expire; replays beyond the window require fresh state reconciliation |
| Training examples | Licensed public data or explicit opt-in with declared purpose and expiry | Record origin, consent version and contributing bundles; withdraw from future training and reissue or retire affected bundles according to the agreement |
| Backups | Proposed 35-day rolling retention | Restricted restore access, expiry tracking, deletion tombstones reapplied before restored tenants can be served |

Tenant offboarding records `graft_directory.deletion_tombstone` and increments `graft_directory.cell_epoch` in the [independent directory database](directory.sql). Fence old leases and publication credentials, stop dispatch, revoke reporters and installation access, and export entitled records. Before purging relational rows, clear repository default profile pointers. Retire workloads and fence reporters. Delete snapshots before sealed scope, and remove sealed scope before deleting frozen membership and inventory gap rows. Delete dependent projection, PR, review, attempt artifact and workload rows before their targets and campaigns. Remove successors before their predecessors and profile children before each profile. Preserve the tombstone, replay it before opening a restored cell, and record backup expiry and verified purge completion.

The independently backed up routing directory is authoritative for the writer epoch and deletion tombstones. Promote a cell by advancing the epoch and ensuring the publication broker checks the authoritative value immediately before each provider credential issuance or write. A stale epoch causes reconciliation and stops the write. Keep epoch and deletion tombstone storage outside the tenant database restore path. During failover drain or revoke old writer credentials, then reconcile remote PRs and current receipts before issuing new writes.

Release infrastructure via reviewed infrastructure-as-code and immutable image digests. Promote through integration, staging, canary cell and regional waves. Expand database schemas first, deploy compatible readers, backfill and reconcile, enable the writer, then remove superseded fields after the compatibility window. Roll back the application and feature flags independently of data migrations. Preserve older model and protocol readers for in-flight attempts. The [acceptance gates](acceptance.md) apply before general availability.
