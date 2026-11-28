# Week 7 prompt — Production rollout evidence and signed reporting

## Prompt

Implement the complete path from a verified source change to current deployment coverage. Read the [deployment protocol](../protocols.md), [production SQL](../production.sql), [OpenAPI contract](../contracts/openapi.yaml), and [coverage cases](../contracts/coverage-cases.sql). Use synthetic signed evidence locally and the approved staging builder and reporter for integration tests.

**API operations** — `listBuilders`, `registerBuilder`, `revokeBuilder`, `submitAttestation`, `submitObservation`, `recordHeartbeat`, `handoverReporter`, `excludeWorkload`, `revokeWorkloadExclusion`, `listWorkloadAssessments`, `getAssessmentArtifact`

**Target directories** — `services/worker`, `services/api`, `adapters`, `apps/console`.

### Build

Integrate the staged builder and Kubernetes reporter proven in Week 2. Focus this milestone on verifying builder subjects, authenticated receipts, reporter handover and reliable projections. Week 8 delivers signed exports.

1. Implement builder list/register/revocation and signed DSSE/in-toto ingestion using the [builder trust policy](../contracts/manifests/builder-trust-policy.schema.json). Map Maven output SLSA evidence to the OCI digest, immutable source, module and profile. Verify the actual image package and exact resolved dependency manifest. Queue the isolated `assess` stage with the campaign’s sealed fix criteria and signed artifact bindings.
2. Authenticate reporter issuer and subject, constrain OIDC discovery and JWKS egress, and ingest full active sets with current generation, revisions, canonical digests and freshness limits. Handle conflicting revisions and authenticated unchanged-set heartbeats.
3. Connect the SQL projection and reassessment jobs to the UI. Revisit retained receipts after live freshness expires. Show mapped draft workloads, exclusion disposition, current digests and verification age. Add scoped assessment history and artifact reads. Reconcile expiry and revocation without relying on new webhooks.
4. Implement reporter handover and audit evidence. Verify that a new generation has unknown coverage until a complete trusted receipt arrives. Surface stale and retired reporters, missing expected workloads, exclusions and status reasons in the dashboard.

### Acceptance

- Replay old-only, mixed, fixed-only, and rolled-back active sets. Exercise the fast rollback and delayed-proof SQL cases without pre-seeding a fixed milestone. Verify stale or conflicting receipts, revoked trust, and invalid issuer/network destinations.
- Prove one unaffected sibling with an artifact attestation for its own module. Revoke the builder that certified an old fix, deploy a clean builder's unpatched image, and verify that the old claim does not turn pending into regressed.
- A PR merge leaves coverage pending or unknown until the artifact and serving state are verified. Fixed coverage requires proof for every current digest. An unresolved mapping blocks full coverage. Exclusions stay distinct from fixed results.
- Demonstrate that corrected proof on a finalized receipt and retention of raw receipts preserve accurate regression status. Run both the documented SQL coverage cases and API integration tests.

### Handoff

Provide staging builder and reporter setup, test replay commands, a reconciled evidence dataset and verified rollback results for Week 8 export signing. Continue to [Week 8](week-08-model-training.md) for the independent model track.
