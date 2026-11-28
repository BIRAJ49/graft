# Runtime protocols and data ownership

The [OpenAPI contract](contracts/openapi.yaml) defines paths, request and response shapes, authentication and error codes. The [worker contract](contracts/work-message.schema.json) defines the private message passed across the execution boundary. PostgreSQL owns transaction state. GitHub owns repository and PR state. Customer build and deployment systems own artifact provenance and live rollout observations.

## Identities and enrollment

1. Enterprise sign-in uses an OIDC authorization-code flow with PKCE. Verify issuer, audience, state, nonce, signature and expiry. Consume state on both success and error callbacks. Resolve memberships from issuer and subject. Tenant selection checks the requested membership, updates server-side active tenant and session generation atomically, and rotates CSRF. The authenticated cookie remains usable if the response is lost. Reread the current session before retrying. Tenant selection and logout use the authentication session store, so they work before a tenant is selected. Use a secure HTTP-only same-site cookie and `Cache-Control: no-store`. [OIDC authorization error response](https://openid.net/specs/openid-connect-core-1_0.html#AuthError)
2. An admin starts a GitHub App installation from that session. Bind single-use state to the admin, tenant, callback and allowlisted return path. A `setup_action=request` callback can represent pending approval; consume state and redirect to settings without attaching a repository. For an installed app, verify the installation, organization and selected repositories with GitHub before granting access. Quarantine authenticated receipts for unclaimed installations and expire them if ownership is never verified. [GitHub App setup URL](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/about-the-setup-url)
3. A tenant admin registers a workload's repository, service, module, build profile digest, environment, reporter issuer and subject, and freshness limit. Activation copies module/profile bindings into the sealed campaign scope. Bind issuer, audience and signing trust to registered policy. Resolve discovery and JWKS only through configured issuer URLs and restricted egress. Reject redirects and private, link-local or metadata destinations unless an explicitly allowlisted private issuer is configured through dedicated routing. Apply the same validation to builder and human identities. A handover increments reporter generation and leaves historical receipts available. The current workload reads unknown until the new reporter provides valid evidence.
4. Workload reporters authenticate using short-lived OIDC workload tokens. Verify issuer, audience, subject, generation authorization and workload on every request. Service-to-service connections use workload identity and mTLS. An inference worker receives a job-scoped object capability. The credential broker alone holds publication authority.
5. An admin registers a builder against a repository, workload identity and immutable signing policy through `POST /v1/builders`. The policy registry resolves the digest to approved trust roots, builder ID, predicate type, source URI patterns, profiles and module mappings. Changing any binding creates a new registration. Revoking the old registration immediately invalidates its contribution to live coverage.

| Principal | Allowed operations | Additional checks |
| --- | --- | --- |
| Admin | Install connector, register reporter, change policy and repository grants, read org evidence | Current membership, explicit tenant, audited reason for grants and handovers |
| Campaign owner | Create, activate, pause, resume, cancel, close and snapshot a campaign | Read seed, manage every selected repo, quota available, expected campaign revision matches |
| Maintainer | Read assigned targets and evidence, approve/reject/edit/defer a proposal | Repository grant and current provider membership. An exclusion needs an owner or admin. |
| Viewer | Read permitted campaign targets and reports | Filter counts and exports before serialization. A filtered dashboard never reveals inaccessible repository names or totals. |
| Reporter | Submit a complete observation for one workload | Bound workload identity, generation and revision; a reporter cannot mark a campaign fixed |
| Builder | Submit signed attestations through the build-attestation endpoint | Subject and issuer bound to one registered builder and repository. The evidence service verifies signature and contents independently. |
| Operator | Reconcile, pause writes, evict a runner or promote a standby | Audited operator role, scoped approval and time limit. Customer content access uses a separately granted incident session. |
| Release operator | Approve or withdraw an immutable engine or evaluator bundle | Tenant-scoped bearer identity. Verify signature, manifest digest, operation-family scorecard and authorization before writing approval. |

| Membership | No repository grant | Read grant | Review grant | Manage grant |
| --- | --- | --- | --- | --- |
| Admin | Organization administration and metadata | Read permitted source/evidence | Also review | Also manage repository scope |
| Campaign owner | Organization-level settings visibility as authorized | Read permitted source/evidence | Also review | Also create, activate or manage a campaign when every scoped repo is granted |
| Maintainer | No repository content | Read | Also accept, edit, reject or defer | Same review rights, with campaign management reserved for the campaign owner or admin |
| Viewer | No repository content | Read | Read | Read |

Organization-wide evidence requires explicit organization-wide authority. Campaign lists return `CampaignSummary`. A detail read adds seed fields only when the actor has the seed repo grant. When the actor can see a target but lacks seed access, return the same scoped summary. Filter counts before serializing them, and recheck grants before returning any stored idempotent response. Check grant and membership at the time of a write. A campaign exclusion requires owner or admin authority plus access to the named workload, its target and the supporting evidence.

## HTTP behavior

Authenticate before object lookup. Return 404 for an inaccessible resource and 403 for a forbidden action on a visible resource. Tenant-admin control-plane operations also check recent authentication. All browser mutations use the CSRF header. A successful browser command stores actor, idempotency key, normalized request digest and serialized response atomically. Scope the digest to the method, route, tenant, semantic body and expected revision. After reauthorization, an exact replay returns its original response. A conflicting reuse yields 409. Operator bundle commands use bearer authentication and actor-scoped idempotency keys. `PATCH /v1/settings` applies only submitted keys at the expected revision and requires at least one policy field.

Maintain cursor ordering by creation time and stable ID, sign the opaque cursor, and bind it to tenant, principal, authorization revision and filters. Return at most 100 rows. An expired or mismatched cursor returns 400. A list is eventually consistent. A signed campaign snapshot is a repeatable audit record. All times are UTC RFC 3339 timestamps. Wire integers stay within the JavaScript safe-integer range. Reject out-of-range IDs and revisions before canonical hashing or persistence.

The authenticated identity can list authorized tenant choices before selecting an active tenant. The seed chooser reads one authorized merged PR's pinned revisions, changed paths and hunk digests before campaign creation. Hash the selected path, pinned revision pair and normalized hunk bytes together. Mark truncated provider responses incomplete. Resolve the pinned tree diff before activating an incomplete seed. [GitHub pull request files](https://docs.github.com/en/rest/pulls/pulls#list-pull-requests-files)

| Failure | HTTP result | Client behavior |
| --- | --- | --- |
| Incorrect input or unsupported schema/operation | 400 or 422 with field-level reason | Correct the input before issuing a new command |
| Expired identity, revoked grant or hidden resource | 401, 403 or 404 | Reauthenticate or refresh the scope |
| Stale campaign revision, conflicting body, duplicate reporter revision with different contents | 409 | Fetch the current record and reconcile. Keep the conflicting evidence in an audit record. |
| Oversized body or noisy tenant | 413 or 429 | Split a scope preview or wait for Retry-After |
| Control-plane outage before durable acknowledgment | 503 | Retry with the same key or delivery identity |

Exact duplicate receipts are acknowledged with 200 after matching the canonical payload digest. An initial observation is stored with 201. A successful GitHub webhook returns 202 after durable storage of the bytes or immutable payload reference, digest and job. Verify the GitHub signature over the raw HTTP body before JSON decoding. Acknowledge supported but irrelevant event subtypes after recording their disposition. Keep the webhook request independent of slow builds. [Webhook handling](https://docs.github.com/en/webhooks/using-webhooks/handling-webhook-deliveries) · [OpenAPI specification](https://spec.openapis.org/oas/v3.1.1.html)

The [CloudWard connector](cloudward-integration.md#private-http-contract) uses a workload-scoped bearer assertion for its private read endpoint. It uses the tenant reader transaction and checks the mapped membership and repository grant on each request.

## Transaction and command boundaries

```mermaid
sequenceDiagram
    actor Owner
    participant API
    participant DB as PostgreSQL
    participant W as Worker
    participant GH as GitHub
    participant CD as Deployment reporter
    Owner->>API: Activate preview at revision and scope digest
    API->>DB: Commit sealed scope and jobs
    W->>DB: Lease job and persist verified publication intent
    W->>GH: Publish draft on deterministic head
    GH-->>API: Signed PR and check events
    API->>DB: Record delivery and reconciliation job
    W->>GH: Reconcile actual merge tree and checks
    CD->>API: Report complete active digest set
    API->>DB: Record observation and projection job
    W->>DB: Join trusted assessments and refresh coverage
    Owner->>API: Read authorized workload states
```

| Command | Transaction and invariants | External work after commit |
| --- | --- | --- |
| Create / preview | Validate grants, seed pointer, scope and command digest. Compare the requested policy digest with the persisted settings revision and snapshot the policy. Persist the draft, predecessor and targets, queue work, and store the original response status/body. The seed SHAs can be empty while the draft waits. | Fetch pinned trees and resolve dependencies. Store both SHAs, normalized fix criteria and its digest, preview digest and summary in one revision-checked update. |
| Edit draft | At the expected draft revision, replace approved selection and scope, clear the previous preview and evaluator, and queue a new preview. Preserve an omitted engine selection. A stale worker result is discarded. | Resolve new inputs. Publish the immutable preview manifest with its exact evaluator, engine, coordinate and version. |
| Update or retire workload | Lock the active workload and match its configuration revision. Update only freshness policy or record terminal retirement and its reason. Retiring revokes reporter access immediately. | Refresh live coverage and notify owners of affected sealed campaigns. Register a successor workload for a new module, profile, or service identity. |
| Activate | Lock the draft. Match the expected revision, preview digest, stored manifest reference and policy-bound engine and evaluator. Verify their approvals, including the optional shadow ranker. An invalidated approval returns a conflict. Seal the same manifest, advance state and write jobs. | Start per-target verification. Shadow outputs stay outside the publication path. |
| Supersede a target attempt | Lock the target row, mark predecessor noncurrent, insert next numbered attempt and enqueue. | Reconcile any published draft for the old base. Link it in the replacement. |
| Publish | Serialize using the repo/base branch publication lane. Check the current writer epoch, attempt, grants and tested tree. Persist a PR intent with stable identity and deterministic branch. | Create or reconcile the provider PR. Update the current head and append per-head verification when a maintainer edits it. |
| Receive observation | Validate full active-set semantics, reporter generation, clock skew and digest syntax. Lock the workload to serialize against handover. Insert immutable receipt or verify replay identity and enqueue projection. | Evaluate any missing artifact proofs and refresh affected campaigns |
| Close | Lock campaign, recompute coverage at a consistent snapshot, check closure rule, persist signed-export intent and advance revision. | Materialize/sign the immutable report, mark it downloadable and notify owners |

Closure requires each in-scope workload to have a verified fixed artifact, affirmative unaffected evidence for its actual workload and build profile, or an active workload-scoped exclusion. A retired workload remains in a sealed campaign and becomes unknown until the owner records an exclusion or creates a successor campaign. Unmapped expected workloads and wholly unmapped repositories block closure. Each missing expected workload counts once. Use a whole-repository gap only when no workload-level inventory is available for that repository. Counts distinguish fixed, unaffected, excluded and unresolved. A time-based job detects stale receipts and expired exclusions. Reconciliation reopens closed campaigns when closure fails. Owners can cancel drafts, active campaigns and paused campaigns. Canceling an unresolved draft preserves the PR reference and invalidates outstanding preview jobs. Draft input changes require the draft state and an expected revision.

| Record | Event and guard | Next state or effect |
| --- | --- | --- |
| Campaign draft | Preview resolved and exact preview revision approved | Seal scope and activate |
| Campaign draft | Owner cancels before activation | Canceled, with any unresolved seed still blank |
| Active or paused campaign | Revision-checked pause, resume or cancel | Paused, active or canceled, as applicable |
| Active campaign | Closure conditions met and snapshot intent persisted | Closed |
| Closed campaign | New evidence invalidates closure | Active with a recorded reason |
| Current attempt | Successful isolated verification against pinned inputs | Ready. Publication advances the separate PR record. |
| Current attempt or open PR | Review accepts or defers | An open PR decision binds the PR ID and expected current head. Acceptance requires the referenced verification to pass for that head. Deferral moves the attempt to deferred. Recheck policy, input and base before resuming. |
| Current attempt | Review rejects or a new base requires replay | Declined or superseded. Allocate a new attempt for new inputs. |
| Open PR | Maintainer edits head | Update the head pointer, append a review decision where applicable, and verify the new head without changing the original attempt. |
| Open PR | GitHub reports merge | Store merge SHA and verify resulting source independently of the PR head or merge-group checks. |
| Publication intent | Remote reconciliation confirms no PR exists and the intent is canceled or permanently failed | Abandoned. Keep the local intent record and release its branch and target reservation. Reconcile ambiguous provider outcomes before abandonment. |
| Open PR | Changed base makes the originating attempt obsolete | Record supersession and reconcile the existing draft. Wait for GitHub to confirm closure before opening a replacement. Honor maintainer edits and route their drafts to the maintainer for disposition. The old draft retains its original attempt and all check evidence. |

## Worker delivery and recovery

Use transactional outbox semantics with the core `work_item` table. Insert the next job in the same transaction as the transition that produced it. The durable key includes stage, tenant, campaign, repository or workload, input revision and immutable input digest. Queue retries reuse the key. An intentional rerun with changed inputs uses a new key.

| Job family | Inputs | Durable output and completion rule |
| --- | --- | --- |
| Discover and index | Seed/target SHA, resolver profile, toolchain digest | Immutable typed-index manifest or a specific resolution failure |
| Rank and plan | Seed and target manifests, rule or ranker bundle, policy and tool digests | Typed operations with bindings, catalog version and evidence, or an abstention |
| Verify | Pinned source, edit plan and trusted runner profile | Diff, built tree and validation manifest tied to all inputs |
| Publish and reconcile | Verified tree, current branch head, attempt and publication intent | Exact branch/PR identity or manual resolution. Publication stays in the broker. |
| Assess | Artifact digest, trusted provenance, built tree, profile, criteria and evaluator digests | Isolated assessment manifest with present, absent or unknown and evidence |
| Project and export | Campaign revision, observation revision, manifest of eligible evidence | Coverage snapshot with row counts and signed artifact object |

The isolated worker envelope covers `index`, `rank`, `verify` and `assess`. Index, verify and assess require a sealed dependency manifest matching the checkout and profile. Record this digest in verification output. The control plane authenticates attestations, starts jobs, validates signed results and projects coverage. The VM worker opens the pinned checkout and evaluates the criteria with a sealed cache. Candidate verification requires its own dependency manifest bound to the post-edit build tree and edit-plan digest. The restricted resolver prepares that cache from the candidate POM set. The offline worker replays the plan and rejects any mismatch. See [build evidence and dependency resolution](build-and-rollout.md). Record each output digest plus the referenced [manifest schema](contracts/manifests/assessment-manifest.schema.json). Workers obtain a short-lived lease and renew before half its duration. Accept outputs only for the matching lease, tenant, input, checkout and current policy. Use queue classes and priority/deadline metadata to keep evidence jobs moving during bulk verification.

Preview indexing uses attempt zero and a provisional scope digest. The campaign read exposes that digest as `preview_digest` once ready. Activation submits the same value and then exposes the sealed `scope_digest`. Rank and verification require a positive attempt. Assessment uses attempt zero and its own pinned artifact identity. Reuse a preview index when source, scope, profile and parser identity still match.

Proposed defaults are a 2-minute lease, 30-second heartbeats and a 30-minute build ceiling, overridable by a tenant's signed profile. A worker that loses its lease stops issuing side effects. Retry transient failures with exponential backoff and jitter, cap at six attempts, and honor provider Retry-After. Invalid plans, revoked credentials, incomplete types and incompatible schemas are classified outcomes. A dead-letter review can create a new authorized attempt with the corrected inputs. Bound database transactions to short I/O operations. All network calls occur outside them.

## Deployment proof and status calculation

The builder posts a signed DSSE envelope to `POST /v1/build-attestations`. Apply the qualified [Maven-to-OCI build and serving protocol](build-and-rollout.md) before crediting the subject. Verify the registered submitter, key, statement and SLSA predicate. The configured build type maps each in-toto subject to the OCI digest reported by deployment, with the approved repository, built revision, Maven module and profile digest. Require these bindings in the signed statement under that build type's declared parameters and source materials. The image-building workflow links the Maven output digest to the final OCI subject. Save one verified subject per reference. Exact replay returns the same references. [DSSE envelope protocol](https://github.com/dsse-lf/dsse/blob/master/protocol.md) · [Build provenance](https://slsa.dev/spec/v1.2/build-provenance)

The isolated evaluator validates the pinned built revision against [fix criteria](contracts/manifests/fix-criteria.schema.json). A shared reactor profile registers several module IDs and each artifact still maps to one exact module. Match API patterns by kind, fully qualified declaring type, method name where relevant and ordered parameter types. For an affected module, evaluate the approved Maven range, forbidden API matches, required replacement calls at affected sites, and trusted build evidence. For a workload whose built module affirmatively has no affected dependency or caller path, return `unaffected` when the evidence establishes that it was outside the fix scope. Removal of a previously affected dependency follows the explicit removal policy and can yield `present`. Missing or incomplete resolution yields `unknown`.

Apply the following rules to one campaign/workload observation in order. The [production SQL view](production.sql) supplies the current evidence status. Historical exports use stored immutable snapshots.

1. The current view uses the current generation's highest committed revision. Handover, stale evidence, empty active set and missing receipts yield **unknown**. At ingestion reject clocks more than two minutes in the future, repeated or malformed digests, and incomplete active sets. Serialize observation, heartbeat and handover commands on the workload row. A heartbeat matches the reporter, current revision and the stored SHA-256 digest of the canonical sorted active set. An older heartbeat leaves freshness unchanged.
2. For each active digest, select matching proof for the campaign, repository, module, profile, approved evaluator and sealed criteria. A withdrawn evaluator, revoked builder or missing proof yields **unknown**.
3. Queue historical projection after a new receipt, new assessment or attestation, trust change, or scope activation. An unchanged heartbeat only extends freshness. Archive each projected receipt as a compact record of its digests, serving revision, observation time and original result. Recompute historical qualification from current proof for every archived outcome, including previously finalized unfixed or partial results. Trust-aware reads and milestone refresh use the same rules. Withdrawn evaluators and revoked builders cease to supply trusted history. Raw receipt expiry leaves the compact records and their proof available for this calculation. An affected artifact that still lacks proof leaves coverage unknown.
4. Draft targets project their selected workloads as unknown. Sealed targets return the current generation, revision and active digests with a separate exclusion disposition. Exclusion leaves the underlying status and evidence intact. Sign exports with the [snapshot contract](contracts/manifests/evidence-snapshot.schema.json), including reconciled counts, criteria, evidence and key ID. The download has a separate expiry.

For `active_set_digest`, reject duplicates, sort digest strings by ASCII value, serialize the bare JSON array with RFC 8785, and hash its UTF-8 bytes. Hash the canonical observation body separately for command replay. This vector is the canonical byte string, with no terminal newline.

```text
["sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"]
```

The digest is `sha256:b7cc444b1f09d1e380d2a82f6ae10447932ce3b91f31b0ab2e659f7a7fdea15f`. Reporters send this digest on heartbeats even when the input order differs.

For audit snapshots, persist the RFC 8785 bytes, parsed JSON and export intent in one repeatable-read transaction. Download a DSSE JSON envelope with `payloadType=application/vnd.graft.evidence+json`, the stored bytes in `payload`, and an Ed25519 signature carrying its key ID. Validate the decoded payload digest and DSSE signature against the tenant key returned by `listEvidenceSigningKeys`; reject revoked keys under the current trust policy. Retries use the snapshot ID and payload digest. Complete signing with the one-way database operation. Reissue an invalidated export as a new snapshot. For counts, assign each mapped workload to exactly one bucket, with exclusion taking precedence, and add every disjoint mapping gap to unresolved and to the denominator. [DSSE envelope protocol](https://github.com/dsse-lf/dsse/blob/master/protocol.md)

The evidence endpoint accepts at most one of `snapshot_id` and `as_of`. With neither, return the latest capture for that campaign. With `as_of`, return the latest capture at or before the specified instant. Return 404 when no authorized capture exists. A pending snapshot returns its signing state without a download URL.

A sealed campaign pins its evaluator for reproducibility. Withdrawing an evaluator invalidates live coverage from that evaluator immediately. To certify coverage under a different evaluator, capture a successor campaign and re-assess the running digests. Preserve links to the superseded campaign and reports.

During preview, the service verifies that each mapped inventory entry names a registered workload with the same service key and environment. The `workload_ids` set must equal the mapped IDs in the expected inventory. Seal both mapped entries and gaps. Signed snapshots declare `coverage_basis=approved_campaign_scope`.

## Versioning and storage lifecycle

Scope manifests, code snapshots, normalized index bundles, model artifacts and reports have a SHA-256 object identity. Use tenant-prefixed object keys, envelope encryption, stage-specific read capabilities and integrity checks. Normalize unordered sets such as active artifact digests by sorting after duplicate detection. Compute the SHA-256 digest of RFC 8785 canonical JSON for semantic idempotency and snapshot signing. Preserve exact raw bytes for GitHub signatures and original envelope bytes for attestation verification. Enforce schema size caps before issuing upload grants. Downloads are tenant- and artifact-scoped, expire within five minutes, and are issued only after rechecking authorization. Use a revocable authenticated download proxy for tenants requiring immediate revocation of issued access. [JSON canonicalization](https://www.rfc-editor.org/rfc/rfc8785)

The attempt points to its verified candidate manifest. Append separate immutable source indexes, base-build comparisons and sanitized failure reports. Issue links by kind and digest after rechecking access to every referenced repository. Assessment artifacts are queried through the exact campaign, workload, module and profile. Preview artifacts are stored at `<tenant>/previews/<preview_digest>/<repo>/<kind>/<content_digest>`. Resolve the kind and content digest from the exact immutable preview after checking target and source grants, then verify the object digest before issuing a download. Store only sanitized reports suitable for the authorized reviewer.

```mermaid
erDiagram
    TENANT ||--o{ REPOSITORY : owns
    TENANT ||--o{ CAMPAIGN : runs
    CAMPAIGN ||--o| CAMPAIGN_SCOPE : seals
    CAMPAIGN ||--o{ TARGET : selects
    REPOSITORY ||--o{ TARGET : contributes
    TARGET ||--o{ ATTEMPT : tracks
    TARGET ||--o{ TARGET_WORKLOAD : maps
    WORKLOAD ||--o{ TARGET_WORKLOAD : identifies
    WORKLOAD ||--o{ DEPLOYMENT_OBSERVATION : reports
    TRUSTED_BUILDER ||--o{ BUILD_ATTESTATION : signs
    TARGET ||--o{ ARTIFACT_ASSESSMENT : evaluates
    CAMPAIGN_SCOPE ||--o{ EVIDENCE_SNAPSHOT : certifies
```

Public APIs use `/v1`. Add optional fields compatibly. Introduce a versioned envelope or a major endpoint for breaking changes. Workers reject unknown message versions before execution and record an unsupported-version outcome. Deploy readers before writers, backfill old records in bounded batches, then enforce stricter constraints. Edge routes and orchestration pin capability versions per adapter. Roll back the writer before removing a reader that supports the newer version.
