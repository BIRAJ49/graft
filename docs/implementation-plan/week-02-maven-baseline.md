# Week 2 prompt — Maven analysis and deterministic patch transfer

## Prompt

Implement the first Java patch-transfer baseline. Use JDK 21 and the profile-pinned Maven distribution for worker builds. Begin with the synthetic reactor and bounded edit catalog. Deliver its preview to the Week 3 console. Require an independent multi-module replay and a live staging Maven-to-OCI-to-serving replay for pilot release. Run the build transfer and staging evidence tracks in parallel. Read the [Graft model design](../model.md), [campaign workflow](../workflow.md), and [reference scenario](../acceptance.md). Work on synthetic repositories and approved historical source.

**API operations** — `listPackagePolicies`, `registerPackagePolicy`, `listBuildProfiles`, `registerBuildProfile`, `readPreviewFixCriteria`

**Target directories** — `services/java-worker`, `services/api`, `docs/contracts`.

### Build

1. Create repeatable fixture repositories under a development fixture generator. Include a shared library with two versions, Billing's reviewed upgrade, an applicable Orders target, an ambiguous Search target, a Reporting target already fixed in source, and an Archive coverage gap. Keep the Maven dependencies controlled and pin all fixture revisions.
2. Validate the [index](../contracts/manifests/index-manifest.schema.json), [edit](../contracts/manifests/edit-plan.schema.json), [verification](../contracts/manifests/validation-manifest.schema.json) and [fix criteria](../contracts/manifests/fix-criteria.schema.json) contracts before implementing a Java/OpenRewrite CLI. Extract the reviewed dependency and typed method changes. Resolve the reactor separately from the edited module. Cover parent properties, BOMs, profiles and sibling callers. Emit `unresolved_type_attribution` and `needs_review` when a relevant lexical/package reference has unresolved types.
3. Store immutable, digest-addressed seed, index, plan and verification manifests. Stage independent dependency caches for the base and edited trees. Run compile and approved tests offline using each tree’s manifest and the target’s pinned Java/Maven profile. Report a version-only build failure separately from an existing failure. Generate the diff from a temporary checkout. Version the deterministic source evaluator so later campaigns can pin the exact rules for assessing built source.
4. Register immutable package policies through the tenant-admin routes. Connect indexing to Week 1's pending preview through a local worker or replay command. Persist pinned seeds, eligible targets, repository-default profiles and module IDs, criteria and preview identity. Emit the typed argument and context features for Week 8. Implement profile read/register and preview fix-criteria read with the documented authorization.
5. Start collecting licensed or explicitly consented paired migration examples for Week 8. Record before/after SHAs, independent target edits, library family, data rights and known lookalikes.

6. In the parallel staging track, implement a disposable replay harness for the [build and serving protocol](../build-and-rollout.md). Bind actual packaged Maven output and resolved inputs to the OCI subject. Read EndpointSlices and platform image digests. Record the mixed, fixed, rollback, lost-watch and stale-package cases with fixture receipts and proof digests. Use authorized staging or public fixture source in an isolated VM. Run customer code after the runner boundary is qualified.

### Acceptance

- Orders builds at the old version, fails when only the dependency changes, and passes after the transferred code edit. A similar method on an unrelated receiver remains byte-for-byte unchanged.
- Search returns an explainable abstention. Reporting is classified with positive source evidence. Archive stays visible in the preview. Replaying pinned inputs produces equivalent manifests and the same diff.
- Replay one real, licensed or authorized multi-module Maven migration in a disposable development VM. Record the base, version-only and transferred-edit builds. Record the staging run and one case where a fixed checkout produced a stale package and coverage stayed unknown. Keep synthetic and staging results identifiable. Record missing access or environment evidence as an open gate.
- One documented command runs the demo and the Java tests. The corpus manifest differentiates fixture-only examples from independent reviewed examples.

### Handoff

Document the replay commands, fixture outputs, independent Maven evidence and first dataset inventory. Give [Week 3](week-03-react-console.md) a ready preview with typed decision evidence.
