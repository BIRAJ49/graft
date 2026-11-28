# Week 9 prompt — Infrastructure, observability, and recovery

## Prompt

Build the repeatable production deployment and operate it in staging. Follow the [operations design](../operations.md), [architecture](../architecture.md), and [release gates](../acceptance.md). Use Terraform, container images, managed PostgreSQL and object storage, private service networking, and disposable Linux VMs for customer workloads. Implement for the authorized deployment provider and record the provider-specific decisions.

**API operations** — `requestOffboarding`

**Target directories** — `infra`, `services/worker`, `adapters`.

### Build

Reuse the Week 5 qualified pilot VM and package broker. Concentrate this milestone on one reproducible pilot cell and its restore, retention, load, and offboarding checks. Qualify additional topology for launch when required.

1. Package the console, API, orchestration worker, inference and evidence services with immutable image references. Deploy the pilot cell with distinct identities for ingress, publishing, evidence, VM provisioning and storage. Bring up staging from infrastructure-as-code. Document tenant routing and promotion to a recovery cell.
2. Recheck the qualified disposable VM driver and package broker in the pilot environment. Use the [package policy](../contracts/manifests/package-policy.schema.json) to configure private Maven routing and broker-held credentials. Verify customer-build admission, VM disposal, approved egress, tenant isolation and writer fencing. Configure signing keys, backups and credential rotation.
3. Implement tenant quotas, fair dispatch, usage accounting and resource limits. Add OpenTelemetry instrumentation, operational metrics/logs/traces, dashboards, and actionable alerts for delivery lag, lease expiry, signature failures, stale coverage, and unexpected cost. Prioritize evidence processing during large build campaigns.
4. Implement offboarding and verify fencing and ordered purge. Keep writer epochs and deletion tombstones in the independent directory database. Measure compacted heartbeats and the hash-partitioned observation ledger with retention deletes. Exercise staged migrations, backup restore, regional promotion, application rollback and model withdrawal.

### Acceptance

- Recreate staging from documented configuration, run the complete fixture, and roll back the application while preserving its latest compatible state.
- Run the pilot load target and the intended launch profile. Record throughput, queue age, p95 receipt handling and cost per accepted change. State which operational objectives the measurements support.
- Demonstrate database and object recovery, no duplicate remote writes after promotion, revoked access after offboarding, and deletion tombstones surviving restore. Run isolation and cross-tenant authorization tests.

### Handoff

Record environment and runbook links, restore and isolation results, measured capacity, test commands and release blockers for [Week 10](week-10-release-and-pilot.md).
