# CloudWard connector

Graft owns patch campaigns and coverage. CloudWard owns workload readiness and incidents. The connector lets CloudWard join those views for an explicitly mapped workload.

```mermaid
flowchart LR
    UI[CloudWard Deployments] --> CW[CloudWard API]
    CW --> Local[CloudWard inventory and agent evidence]
    CW -->|Scoped read over HTTPS| API[Graft private API]
    API -->|Tenant reader transaction| DB[Graft workload evidence and PR snapshots]
```

## Configure the connector

1. Register the Graft workload under the intended tenant and repository. Record its workload UUID, numeric repository ID, and environment for the CloudWard service mapping.
2. Confirm an existing Graft membership for each CloudWard user who should see coverage. Grant the required repository read access.
3. Supply `GRAFT_CLOUDWARD_READ_KEY` to both API processes through runtime secret injection. Use a dedicated random key of at least 32 bytes, distinct from both services' session keys. Keep assertions and keys out of application logs.
4. Set `GRAFT_CLOUDWARD_IDENTITIES` on Graft's API process to a JSON array. Each object contains `workspace_id` and `user_id` from CloudWard and `tenant_id`, `issuer`, and `subject` from the Graft membership. Each workspace maps to one Graft tenant. Bind each user separately.
5. Route CloudWard's backend to the private Graft HTTPS origin. Set its origin and workload mapping using `CloudWard/docs/operations/graft.md` in the CloudWard repository. Keep the two hosts synchronized to a reliable time source.

The connector is disabled by default. To disable it after enrollment, remove the read key and identity bindings from Graft's runtime configuration. To revoke one user's visibility, remove the binding or revoke the applicable Graft repository grant. A workload retirement or disabled repository also removes access through this route.

## Private HTTP contract

`GET /internal/v1/cloudward/workloads/{workload_id}/patch-status` accepts one workload UUID and an `Authorization: Bearer` assertion from the CloudWard API. The signature uses the `cloudward-patch-status-v1` purpose. The assertion carries `workspace_id`, `user_id`, `workload_id`, and `expires_at`. CloudWard issues it for 30 seconds. Graft verifies the signature, expiry, and requested workload and rejects assertions expiring more than 60 seconds ahead. It resolves the Graft tenant and principal from the configured binding and uses the current membership and grant in the tenant-scoped read transaction.

| Response | Meaning |
| --- | --- |
| `200` | The workload, repository, and patch coverage for up to 20 campaigns are visible to the mapped user. |
| `401` | The assertion is invalid, expired, out of scope, or the mapped Graft membership is unavailable. |
| `404` | The connector is disabled, the identity is unbound, or the workload or repository is inaccessible. |
| `422` | The request path contains an invalid workload UUID. |
| `503` | The database could not complete the read. |

The response includes `workload_id`, `repo_id`, `repository`, `environment`, `campaigns`, and `truncated`. Each campaign entry includes its ID and lifecycle state, coverage `status`, workload `disposition`, a `regression` flag, `last_observed_at`, and `active_artifact_digests`. Entries are ordered by campaign creation time and ID, newest first. Responses use `Cache-Control: no-store`. The endpoint is part of the private integration contract.

CloudWard opts in to Week 5 attempt metadata through `?include_verification=true`. Each campaign then includes a nullable `verification` object with the current target attempt number, state, and whether its scope is complete. The caller needs current access to both the seed and target repositories, and both repositories and installations must be enabled. Coverage still follows the linked target's grant. The response shape for callers using the default query is unchanged.

The independent `include_publication=true` option adds a nullable `publication` object with the attempt number, state, recorded PR number, head and merge SHAs, and the latest reconciliation time. It includes outcomes for the exact PR head, current merge group, and actual merge source when those checks were observed. Both repositories and their installations must be enabled. As in Graft's attempt API, a target-only maintainer with a review grant can see publication metadata. Seed source, verification manifests, and review decisions stay in Graft. Apply migration `0010_observed_pr_checks` and reconcile existing recorded PRs to populate their check snapshots.

Coverage comes from the `current_workload_evidence` view. Fresh, complete serving observations and trusted assessments determine whether coverage is pending, partial, fixed, regressed, or unaffected. Unsealed scope, stale observations, or missing evidence can yield `unknown`. The response returns an empty digest array for unknown coverage. Exclusions appear separately in `disposition`. See [build provenance and serving evidence](build-and-rollout.md) for the evidence requirements.

## Verify the connector

Run the following from the Graft repository root.

```sh
uv run --frozen pytest services/api/tests/test_cloudward.py
uv run --frozen python docs/contracts/bundle_openapi.py --check
uv run --frozen python docs/contracts/verify_contracts.py
```

For live staging acceptance, use an authorized campaign and workload with verified build artifacts. Confirm that the workload's complete serving set produces the expected coverage in CloudWard. Exercise a mixed canary, a rollback to an assessed unpatched image, an expired observation, and a revoked grant. Record the observed image digests, coverage, timestamps, and request IDs.

The read path includes Week 5 verification attempts and Week 6 recorded PRs. Graft owns maintainer review. Live publication requires a qualified runner, package broker, and GitHub write adapter. Automated live coverage also requires trusted build intake and serving observations. See the [implementation roadmap](implementation-plan/roadmap.md).
